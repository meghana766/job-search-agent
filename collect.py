"""
Phase 1 - Job collector.

Reads companies.csv (the registry), fetches open jobs from four public ATS
APIs (Greenhouse, Lever, Ashby, SmartRecruiters), from iCIMS career pages and
from SAP SuccessFactors public job feeds, several boards at a time,
keeps only India jobs posted in the last N days, de-duplicates them, and
stores them in jobs.db (SQLite).

No API key, no login, no LLM. Pure data collection.
Run:  python collect.py
"""

import csv, json, sqlite3, re, html, socket, sys, threading, time
import urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import quote, unquote

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

# ---------------------------------------------------------------- settings
BASE      = Path(__file__).resolve().parent
DB        = BASE / "jobs.db"
REGISTRY  = BASE / "companies.csv"
EXPORT    = BASE / "jobs_latest.csv"
LAST_DAYS = 2

# Not direct employers: aggregators, recruiters posting for other companies, and
# test boards. Never fetched or shortlisted, even if one slips into
# companies.csv. All lower case. boards.py uses this same list.
BLOCKLIST = {
    "jobgether",
    # recruiters / re-posters
    "weekdayworks", "jobsforhumanity", "aarnahrsolutionspvtltd", "fiddichconsulting",
    "squircleitconsultingservicespvtltd", "kgtiger2", "webleetechnologies", "ph7",
    "getwingapp", "workspend",
    # test / demo boards
    "dev2", "interviewmaster", "testnisc",
}
TIMEOUT   = 45
UA        = {"User-Agent": "personal-job-search/0.1 (individual use)"}

# If the internet drops mid-run, don't let every remaining board time out one
# by one (that once took 2 hours): pause, wait for the connection, retry the
# board. Still down after OUTAGE_WAIT_MIN -> stop; the rest are tried next run.
OUTAGE_WAIT_MIN    = 10
OUTAGE_CHECK_EVERY = 20      # seconds between checks while waiting
# Boards are fetched in parallel: this many at a time from each platform, so no
# single site gets hit hard.
PER_ATS     = 3
BOARD_PAUSE = 0.6            # seconds a worker rests after each board
NET_HOSTS = [("boards-api.greenhouse.io", 443), ("api.lever.co", 443)]

# India cities we care about (brief). Chennai is listed but not a target city.
INDIA_CITIES = {
    "bengaluru": "Bengaluru", "bangalore": "Bengaluru", "banglore": "Bengaluru",
    "mumbai": "Mumbai", "hyderabad": "Hyderabad", "pune": "Pune",
    "gurugram": "Gurugram", "gurgaon": "Gurugram",
    "noida": "Noida", "delhi": "Delhi", "new delhi": "Delhi",
    "chennai": "Chennai", "kolkata": "Kolkata", "ahmedabad": "Ahmedabad",
}

# ---------------------------------------------------------------- helpers
def get(url):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return r.read().decode("utf-8", "replace")

def online(timeout=5):
    for host, port in NET_HOSTS:
        try:
            socket.create_connection((host, port), timeout=timeout).close()
            return True
        except OSError:
            continue
    return False

def wait_for_internet(max_min=None):
    """Check every OUTAGE_CHECK_EVERY seconds; True as soon as we're back online."""
    max_min = OUTAGE_WAIT_MIN if max_min is None else max_min
    deadline = time.time() + max_min * 60
    while time.time() < deadline:
        time.sleep(OUTAGE_CHECK_EVERY)
        if online():
            return True
    return online()

def network_error(e):
    """True for connection / DNS / timeout problems - not for HTTP 404 etc."""
    return isinstance(e, OSError) and not isinstance(e, urllib.error.HTTPError)

def to_utc(val):
    """Turn an epoch-ms int or an ISO string into a UTC datetime (or None)."""
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return datetime.fromtimestamp(val / 1000, tz=timezone.utc)
    s = str(val).strip()
    if not s:
        return None
    if s.isdigit():
        return datetime.fromtimestamp(int(s) / 1000, tz=timezone.utc)
    s = s.replace("Z", "+00:00")
    s = re.sub(r"\.\d+", "", s)          # drop fractional seconds
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        try:
            dt = datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S")
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)

def plain(text, limit=20000):
    """Strip HTML tags and collapse whitespace."""
    if not text:
        return ""
    t = html.unescape(text)
    t = re.sub(r"<[^>]+>", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t[:limit]

def india_info(location_str, country=None):
    """Return (is_india, normalized_city, is_remote_india)."""
    loc = (location_str or "").lower()
    is_india = False
    city = None
    if country and str(country).lower() in ("in", "india"):
        is_india = True
    if re.search(r"\bindia\b", loc):
        is_india = True
    for key, norm in INDIA_CITIES.items():
        if re.search(r"\b" + re.escape(key) + r"\b", loc):
            city = norm
            is_india = True
            break
    remote_india = is_india and ("remote" in loc)
    return is_india, city, remote_india

# ---------------------------------------------------------------- adapters
# Each adapter returns a list of normalized job dicts.

def greenhouse(company, ident):
    data = json.loads(get(f"https://boards-api.greenhouse.io/v1/boards/{ident}/jobs?content=true"))
    out = []
    for j in data.get("jobs", []):
        loc = (j.get("location") or {}).get("name", "")
        is_in, city, rem = india_info(loc)
        if not is_in:
            continue
        out.append(dict(
            company=company, ats="greenhouse", source_id=ident,
            job_id=str(j.get("id")), title=j.get("title", ""),
            location_raw=loc, city=city, remote_india=int(rem),
            posted_at=to_utc(j.get("first_published")),
            url=j.get("absolute_url", ""),
            description=plain(j.get("content", "")),
        ))
    return out

def lever(company, ident):
    data = json.loads(get(f"https://api.lever.co/v0/postings/{ident}?mode=json"))
    out = []
    for j in data:
        cats = j.get("categories") or {}
        loc = cats.get("location", "") or ""
        all_loc = " ".join(cats.get("allLocations", []) or [])
        is_in, city, rem = india_info(loc + " " + all_loc)
        if not is_in:
            continue
        out.append(dict(
            company=company, ats="lever", source_id=ident,
            job_id=str(j.get("id")), title=j.get("text", ""),
            location_raw=loc, city=city, remote_india=int(rem),
            posted_at=to_utc(j.get("createdAt")),
            url=j.get("hostedUrl", ""),
            description=plain(" ".join(
                [j.get("descriptionPlain", "")]
                + [(l.get("text", "") + " " + l.get("content", "")) for l in (j.get("lists") or [])]
                + [j.get("additionalPlain", "")])),
        ))
    return out

def ashby(company, ident):
    data = json.loads(get(f"https://api.ashbyhq.com/posting-api/job-board/{ident}"))
    out = []
    for j in data.get("jobs", []):
        loc = j.get("location", "") or ""
        sec = ";".join([s.get("location", "") for s in (j.get("secondaryLocations") or [])])
        country = ((j.get("address") or {}).get("postalAddress") or {}).get("addressCountry")
        is_in, city, rem = india_info(loc + " " + sec, country)
        if not is_in:
            continue
        out.append(dict(
            company=company, ats="ashby", source_id=ident,
            job_id=str(j.get("id")), title=j.get("title", ""),
            location_raw=(loc or sec), city=city,
            remote_india=int(bool(j.get("isRemote")) and is_in),
            posted_at=to_utc(j.get("publishedAt")),
            url=j.get("jobUrl") or j.get("applyUrl", ""),
            description=plain(j.get("descriptionPlain", "")),
        ))
    return out

def sr_description(ident, jid):
    """Full text of one SmartRecruiters posting (its list feed carries none).
    The company blurb is left out so e.g. 'founded 15 years ago' can't be
    mistaken for an experience requirement. Returns "" on any failure."""
    try:
        d = json.loads(get(f"https://api.smartrecruiters.com/v1/companies/{ident}/postings/{jid}"))
    except Exception:
        return ""
    secs = (d.get("jobAd") or {}).get("sections") or {}
    return plain(" ".join((secs.get(k) or {}).get("text") or ""
                          for k in ("jobDescription", "qualifications", "additionalInformation")))

def smartrecruiters(company, ident):
    # country=in filters to India server-side. No description in the list call
    # - main() fetches it with sr_description() for recent jobs only.
    out = []
    offset, limit = 0, 100
    while True:
        data = json.loads(get(
            f"https://api.smartrecruiters.com/v1/companies/{ident}/postings"
            f"?country=in&limit={limit}&offset={offset}"))
        content = data.get("content", [])
        if not content:
            break
        for j in content:
            loc = j.get("location") or {}
            locstr = loc.get("fullLocation") or ", ".join(
                filter(None, [loc.get("city"), loc.get("region"), loc.get("country")]))
            _, city, _ = india_info(locstr, loc.get("country"))
            jid = str(j.get("id"))
            out.append(dict(
                company=company, ats="smartrecruiters", source_id=ident,
                job_id=jid, title=j.get("name", ""),
                location_raw=locstr, city=city,
                remote_india=int(bool(loc.get("remote"))),
                posted_at=to_utc(j.get("releasedDate")),
                url=f"https://jobs.smartrecruiters.com/{ident}/{jid}",
                description="",
            ))
        offset += limit
        if offset >= data.get("totalFound", 0) or offset >= 500:
            break
        time.sleep(0.4)
    return out

# ---------------------------------------------------------------- iCIMS
# iCIMS has no public job API, so this reads each company's public careers
# pages (identifier = the portal sub-domain, e.g. "in-careers-seismic").
# The list page gives title, link and location; the posting date and the
# description come from the job's own page (its standard JobPosting block).
# That page is opened once per job - icims_fill() caches it in jobs.db.
ICIMS_ROW    = re.compile(r'<li class="iCIMS_JobCardItem">(.*?)</li>', re.S)
ICIMS_LINK   = re.compile(r'href="((?:https://[^"/]+)?/jobs/(\d+)/([^/"?]+)/job)[^"]*"[^>]*?title="\d+ - ([^"]*)"', re.S)
ICIMS_LOC    = re.compile(r'Job Locations</span>\s*<span[^>]*>(.*?)</span>', re.S)
ICIMS_SPAN   = re.compile(r'<span[^>]*>\s*([^<]+?)\s*</span>', re.S)
ICIMS_LOCVAL = re.compile(r'^[A-Z]{2}-\S')          # iCIMS location format: IN-KA-Bengaluru
ICIMS_REMOTE = re.compile(r'Remote</dt>\s*<dd[^>]*>\s*<span[^>]*>\s*([^<]*?)\s*</span>', re.S)
ICIMS_PAGES  = re.compile(r'Page\s+\d+\s+of\s+(\d+)', re.I)
ICIMS_LD     = re.compile(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', re.S)
ICIMS_MAX_PAGES = 25

def icims(company, ident):
    base = f"https://{ident}.icims.com"
    first = get(f"{base}/jobs/search?pr=0&in_iframe=1")
    if "iCIMS_JobCardItem" not in first:
        if "window.top.location" in first:
            raise RuntimeError("iCIMS list redirects to the company's own careers site - can't read it here")
        return []                                   # no openings right now
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", first))
    m = ICIMS_PAGES.search(text)
    pages = min(int(m.group(1)), ICIMS_MAX_PAGES) if m else 1
    out = []
    for pr in range(pages):
        if pr:
            time.sleep(0.4)
        body = first if pr == 0 else get(f"{base}/jobs/search?pr={pr}&in_iframe=1")
        for row in ICIMS_ROW.findall(body):
            lm = ICIMS_LINK.search(row)
            if not lm:
                continue
            url, jid, slug, title = lm.groups()
            if url.startswith("/"):
                url = base + url
            locs = [plain(x) for x in ICIMS_LOC.findall(row)]
            if not locs:      # some portals label the field differently - match the value's format
                locs = [v for v in (plain(x) for x in ICIMS_SPAN.findall(row)) if ICIMS_LOCVAL.match(v)]
            loc = " | ".join(locs)
            country = "IN" if re.search(r'(^|[\s|,;])IN-', loc) else None
            is_in, city, rem = india_info(loc, country)
            if not is_in:
                continue
            rm = ICIMS_REMOTE.search(row)
            remote = rem or bool(rm and rm.group(1).strip().lower().startswith("y"))
            out.append(dict(
                company=company, ats="icims", source_id=ident,
                job_id=f"{ident}-{jid}", title=html.unescape(title).strip(),
                location_raw=loc, city=city, remote_india=int(remote),
                posted_at=None,                         # filled in by icims_fill()
                url=url.split("?")[0], description=""))
    return out

def icims_detail(url):
    """The JobPosting block of one iCIMS job page, or None."""
    try:
        body = get(url + "?in_iframe=1")
    except Exception:
        return None
    for raw in ICIMS_LD.findall(body):
        for attempt in (raw.strip(), html.unescape(raw.strip())):
            try:
                d = json.loads(attempt)
            except Exception:
                continue
            for x in (d if isinstance(d, list) else [d]):
                if isinstance(x, dict) and x.get("@type") == "JobPosting":
                    return x
            break
    return None

def icims_fill(cur, jobs):
    """Give each iCIMS job its posting date and description from its own page.
    Cached in jobs.db (icims_dates), so each job page is opened only once.
    Returns how many job pages were opened this run."""
    cur.execute("CREATE TABLE IF NOT EXISTS icims_dates "
                "(uid TEXT PRIMARY KEY, posted_at TEXT, description TEXT)")
    opened = 0
    for j in jobs:
        uid = f'icims:{j["job_id"]}'
        row = cur.execute("SELECT posted_at, description FROM icims_dates WHERE uid=?",
                          (uid,)).fetchone()
        if row:
            j["posted_at"] = to_utc(row[0]) if row[0] else None
            j["description"] = row[1] or ""
            continue
        d = icims_detail(j["url"])
        opened += 1
        time.sleep(0.4)
        if not d:
            continue                                # not cached -> tried again next run
        j["posted_at"] = to_utc(d.get("datePosted"))
        j["description"] = plain(d.get("description", ""))
        if d.get("title"):
            j["title"] = html.unescape(str(d["title"])).strip()
        places = d.get("jobLocation") or []
        for place in (places if isinstance(places, list) else [places]):
            a = (place or {}).get("address") or {} if isinstance(place, dict) else {}
            if str(a.get("addressCountry", "")).upper() in ("IN", "IND", "INDIA"):
                _, city, _ = india_info(str(a.get("addressLocality", "")), "IN")
                if city:
                    j["city"] = city
                break
        cur.execute("INSERT OR REPLACE INTO icims_dates VALUES (?, ?, ?)",
                    (uid, j["posted_at"].isoformat() if j["posted_at"] else "", j["description"]))
    return opened

# ---------------------------------------------------------------- SuccessFactors
# Each company's public job feed (identifier = "host/company code", e.g.
# "career2.successfactors.eu/cargill"). Field names and date formats differ per
# company. Feeds without a usable date: sf_fill() uses the day a job was first
# seen instead (jobs already there on the first visit never count as new).
SF_MAX_BYTES = 120_000_000
SF_JOB   = re.compile(r"<Job>(.*?)</Job>", re.S)
SF_DESC  = re.compile(r"<Job-Description>(.*?)</Job-Description>", re.S)
SF_FIELD = re.compile(r"<label>(.*?)</label>\s*<value>(.*?)</value>", re.S)
SF_PLACE = re.compile(r"country|state|province|region|city|location", re.I)
SF_DATE  = re.compile(r"^(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})$")

def _sf_text(s):
    return html.unescape(re.sub(r"<!\[CDATA\[|\]\]>", "", s or "")).strip()

def _sf_tag(tag, job):
    m = re.search(rf"<{tag}>(.*?)</{tag}>", job, re.S)
    return _sf_text(m.group(1)) if m else ""

def sf_dates(raw):
    """Read a feed's dates. Returns one datetime / None per input. The day/month
    order is worked out from the whole feed; if that's impossible, all are None."""
    parts = [SF_DATE.match(x or "") for x in raw]
    nums = [(int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None for m in parts]
    day_first   = any(n and n[0] > 12 for n in nums)
    month_first = any(n and n[1] > 12 for n in nums)
    now, out = datetime.now(timezone.utc), []
    for x, n in zip(raw, nums):
        d = None
        if n and day_first != month_first:
            day, mon = (n[0], n[1]) if day_first else (n[1], n[0])
            try:
                d = datetime(n[2], mon, day, 23, 59, tzinfo=timezone.utc)
            except ValueError:
                d = None
        elif not n and re.match(r"^\d{4}-\d\d-\d\d", x or ""):
            d = to_utc(x)
            d = d and d.replace(hour=23, minute=59)
        out.append(min(d, now) if d else None)
    return out

def successfactors(company, ident):
    host, code = ident.split("/", 1)
    c = quote(unquote(code))
    req = urllib.request.Request(
        f"https://{host}/career?company={c}&career_ns=job_listing_summary&resultType=XML", headers=UA)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        raw = r.read(SF_MAX_BYTES + 1)
    if len(raw) > SF_MAX_BYTES:
        raise RuntimeError("SuccessFactors feed too large")
    body = raw.decode("utf-8", "replace")
    if "<Job-Listing>" not in body[:500]:
        raise RuntimeError("no public SuccessFactors feed")
    if "</Job-Listing>" not in body[-500:]:
        raise RuntimeError("SuccessFactors feed was cut off")
    jobs = []
    for m in SF_JOB.finditer(body):
        job  = m.group(1)
        meta = SF_DESC.sub("", job)
        places = [_sf_text(v) for l, v in SF_FIELD.findall(meta)
                  if SF_PLACE.search(_sf_text(l)) and "zip" not in l.lower()]
        loc = " | ".join(p for p in [_sf_tag("Location", meta)] + places if p)
        jobs.append((job, meta, loc))
    dates = sf_dates([_sf_tag("Posted-Date", meta) for _, meta, _ in jobs])
    out = []
    for (job, meta, loc), posted in zip(jobs, dates):
        is_in, city, rem = india_info(loc)
        rid = _sf_tag("ReqId", meta)
        if not is_in or not rid:
            continue
        d = SF_DESC.search(job)
        out.append(dict(
            company=company, ats="successfactors", source_id=ident,
            job_id=f"{ident}-{rid}", title=_sf_tag("JobTitle", meta),
            location_raw=loc[:200], city=city, remote_india=int(rem),
            posted_at=posted,
            url=f"https://{host}/career?career_ns=job_listing&company={c}"
                f"&navBarLevel=JOB_SEARCH&career_job_req_id={quote(rid)}",
            description=plain(_sf_text(d.group(1))) if d else ""))
    return out

def sf_fill(cur, ident, jobs):
    """Give jobs from date-less feeds the day they were first seen."""
    cur.execute("CREATE TABLE IF NOT EXISTS sf_seen (uid TEXT PRIMARY KEY, seen TEXT)")
    mark = f"{ident}#first-visit"
    first = cur.execute("SELECT 1 FROM sf_seen WHERE uid=?", (mark,)).fetchone() is None
    now = datetime.now(timezone.utc).isoformat()
    for j in jobs:
        uid = f'successfactors:{j["job_id"]}'
        cur.execute("INSERT OR IGNORE INTO sf_seen VALUES (?,?)", (uid, "" if first else now))
        if j["posted_at"] is None:
            seen = cur.execute("SELECT seen FROM sf_seen WHERE uid=?", (uid,)).fetchone()[0]
            j["posted_at"] = to_utc(seen) if seen else None
    cur.execute("INSERT OR IGNORE INTO sf_seen VALUES (?,?)", (mark, now))

# ---------------------------------------------------------------- Workable
# One call per company returns every open job with its description.
# identifier = the company's name in apply.workable.com/<identifier>
def workable(company, ident):
    data = json.loads(get(f"https://apply.workable.com/api/v1/widget/accounts/{ident}?details=true"))
    out = []
    for j in data.get("jobs", []):
        places = j.get("locations") or [{"country": j.get("country"), "city": j.get("city"),
                                         "region": j.get("state")}]
        text = " ".join(" ".join(filter(None, [p.get("city"), p.get("region"), p.get("country")]))
                        for p in places)
        is_in, city, rem = india_info(text, next((p.get("countryCode") for p in places
                                                  if str(p.get("countryCode")).upper() == "IN"), None))
        if not is_in:
            continue
        out.append(dict(
            company=company, ats="workable", source_id=ident,
            job_id=str(j.get("shortcode")), title=j.get("title", ""),
            location_raw=text.strip(), city=city,
            remote_india=int(rem or (str(j.get("telecommuting")).lower() == "true")),
            posted_at=to_utc(j.get("published_on") or j.get("created_at")),
            url=j.get("url") or f"https://apply.workable.com/j/{j.get('shortcode')}",
            description=plain(j.get("description", ""))))
    return out

# ---------------------------------------------------------------- Workday
# Public search feed of a Workday careers site. identifier = "tenant.wdN/Site",
# e.g. "nvidia.wd5/NVIDIAExternalCareerSite". The list only says "Posted 3 Days
# Ago", so a job's own page is opened (once, only for jobs posted in the last
# WD_DETAIL_DAYS) to get the exact date, the full location and the description.
WD_DETAIL_DAYS = 3
WD_MAX_JOBS    = 300

def post_json(url, body):
    req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                 headers=dict(UA, **{"Content-Type": "application/json",
                                                     "Accept": "application/json"}))
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return r.read().decode("utf-8", "replace")

def wd_age_days(text):
    t = (text or "").lower()
    if "today" in t:
        return 0
    if "yesterday" in t:
        return 1
    m = re.search(r"(\d+)\+?\s*days? ago", t)
    return int(m.group(1)) if m else None

def wd_detail(base, tenant, site, path):
    """The job's own record, or None (Workday answers 429 when asked too fast)."""
    for attempt in (1, 2):
        try:
            return json.loads(get(f"{base}/wday/cxs/{tenant}/{site}{path}")).get("jobPostingInfo") or {}
        except urllib.error.HTTPError as e:
            if e.code != 429:
                return None
            time.sleep(4)
        except Exception:
            return None
    return None

def workday(company, ident):
    hostpart, site = ident.split("/", 1)
    tenant, wd = hostpart.split(".", 1)
    base = f"https://{tenant}.{wd}.myworkdayjobs.com"
    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    out, offset = [], 0
    while offset < WD_MAX_JOBS:
        data = json.loads(post_json(f"{base}/wday/cxs/{tenant}/{site}/jobs",
                                    {"appliedFacets": {}, "limit": 20, "offset": offset,
                                     "searchText": "India"}))
        posts = data.get("jobPostings") or []
        if offset == 0:
            total = data.get("total") or 0      # Workday reports it on the first page only
        for j in posts:
            loc = j.get("locationsText", "") or ""
            age = wd_age_days(j.get("postedOn"))
            many = bool(re.fullmatch(r"\d+ locations?", loc.strip(), re.I))
            is_in, city, rem = india_info(loc)
            if not is_in and not many:
                continue
            path = j.get("externalPath", "")
            jid = (j.get("bulletFields") or [path.rsplit("_", 1)[-1]])[0]
            posted = today - timedelta(days=age) if age is not None else None
            desc = ""
            if age is not None and age <= WD_DETAIL_DAYS:
                info = wd_detail(base, tenant, site, path)
                time.sleep(1.0)
                if info:
                    where = " ".join([info.get("location") or ""] + list(info.get("additionalLocations") or []))
                    is_in, city, rem = india_info(where, (info.get("country") or {}).get("descriptor"))
                    loc = info.get("location") or loc
                    posted = to_utc(info.get("startDate")) or posted
                    desc = plain(info.get("jobDescription", ""))
                elif many:
                    continue                      # can't tell where it is
            elif many:
                continue                          # old and unclear: not needed
            if not is_in:
                continue
            out.append(dict(
                company=company, ats="workday", source_id=ident, job_id=str(jid),
                title=j.get("title", ""), location_raw=loc, city=city,
                remote_india=int(rem), posted_at=posted,
                url=f"{base}/{site}{path}", description=desc))
        offset += 20
        if not posts or offset >= total:
            break
        time.sleep(0.4)
    return out

# ---------------------------------------------------------------- Oracle
# Oracle Recruiting Cloud (Oracle HCM) careers sites. identifier =
# "<host>/<SiteNumber>", e.g. "eeho.fa.us2.oraclecloud.com/CX_1". The list is
# read newest first; the full text is fetched once per job posted in the last
# ORA_DETAIL_DAYS.
ORA_DETAIL_DAYS = 3
ORA_PAGE, ORA_MAX_PAGES, ORA_STOP_DAYS = 25, 24, 14

def oracle(company, ident):
    host, site = ident.split("/", 1)
    api = f"https://{host}/hcmRestApi/resources/latest"
    now = datetime.now(timezone.utc)
    out = []
    for page in range(ORA_MAX_PAGES):
        data = json.loads(get(
            f"{api}/recruitingCEJobRequisitions?onlyData=true&expand=requisitionList.secondaryLocations"
            f"&finder=findReqs;siteNumber={site},limit={ORA_PAGE},offset={page * ORA_PAGE},"
            f"sortBy=POSTING_DATES_DESC"))
        items = data.get("items") or [{}]
        reqs = items[0].get("requisitionList") or []
        newest_old = True
        for r in reqs:
            posted = to_utc(r.get("PostedDate"))
            if posted and (now - posted).days <= ORA_STOP_DAYS:
                newest_old = False
            places = [r.get("PrimaryLocation") or ""] + [s.get("Name") or "" for s in (r.get("secondaryLocations") or [])]
            loc = r.get("PrimaryLocation") or ""
            is_in, city, rem = india_info(" ".join(places), r.get("PrimaryLocationCountry"))
            if not is_in:
                continue
            rid = str(r.get("Id"))
            desc = plain(r.get("ShortDescriptionStr") or "")
            if posted and (now - posted).days <= ORA_DETAIL_DAYS:
                try:
                    d = json.loads(get(f'{api}/recruitingCEJobRequisitionDetails?onlyData=true'
                                       f'&finder=ById;Id="{rid}",siteNumber={site}'))["items"][0]
                    desc = plain(" ".join(d.get(k) or "" for k in (
                        "ExternalDescriptionStr", "ExternalResponsibilitiesStr", "ExternalQualificationsStr"))) or desc
                    posted = to_utc(d.get("ExternalPostedStartDate")) or posted
                except Exception:
                    pass
                time.sleep(0.3)
            out.append(dict(
                company=company, ats="oracle", source_id=ident, job_id=rid,
                title=r.get("Title", ""), location_raw=loc, city=city, remote_india=int(rem),
                posted_at=posted,
                url=f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{rid}",
                description=desc))
        if len(reqs) < ORA_PAGE or newest_old:
            break
        time.sleep(0.4)
    return out

ADAPTERS = {
    "greenhouse": greenhouse, "lever": lever,
    "ashby": ashby, "smartrecruiters": smartrecruiters,
    "icims": icims, "successfactors": successfactors,
    "workable": workable, "workday": workday, "oracle": oracle,
}

# ---------------------------------------------------------------- fetching
class Fetcher:
    """Fetches boards in parallel. If the internet drops, every worker waits at
    the same gate; still down after OUTAGE_WAIT_MIN -> the rest are skipped."""
    def __init__(self):
        self.gate, self.stopped, self.pauses = threading.Lock(), False, 0

    def back_online(self, name):
        with self.gate:
            if self.stopped:
                return False
            if online():
                return True
            self.pauses += 1
            print(f"[wait] internet dropped at {name} - checking every "
                  f"{OUTAGE_CHECK_EVERY}s for up to {OUTAGE_WAIT_MIN} min")
            if wait_for_internet():
                print(f"[ok]  internet is back - retrying {name}")
                return True
            self.stopped = True
            print(f"[stop] still no internet after {OUTAGE_WAIT_MIN} min - "
                  "the remaining boards are tried again next run")
            return False

    def fetch(self, name, ats, ident):
        """Return (status, jobs). status: ok / fail / skipped."""
        for attempt in (1, 2, 3):
            if self.stopped:
                return "skipped", None
            try:
                jobs = ADAPTERS[ats](name, ident)
                time.sleep(BOARD_PAUSE)
                return "ok", jobs
            except urllib.error.HTTPError as e:
                if e.code in (429, 500, 502, 503, 504) and attempt < 3:
                    time.sleep(5 * attempt)
                    continue
                print(f"[fail] {name:<14} {ats}:{ident}  HTTP {e.code}")
                return "fail", None
            except Exception as e:
                if network_error(e) and attempt < 3:
                    if not self.back_online(name):
                        return "skipped", None
                    time.sleep(2 * attempt)
                    continue
                print(f"[fail] {name:<14} {ats}:{ident}  {e}")
                return "fail", None

# ---------------------------------------------------------------- database
CREATE = """
CREATE TABLE IF NOT EXISTS jobs (
    uid          TEXT PRIMARY KEY,
    company      TEXT, ats TEXT, source_id TEXT, job_id TEXT,
    title        TEXT, location_raw TEXT, city TEXT, remote_india INT,
    posted_at    TEXT, url TEXT, description TEXT,
    first_seen   TEXT
);
"""

def main():
    days = LAST_DAYS
    if "--days" in sys.argv:
        days = float(sys.argv[sys.argv.index("--days") + 1])   # e.g. --days 1 = last 24h
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    con = sqlite3.connect(DB)
    cur = con.cursor()
    cur.execute(CREATE)
    con.commit()

    with open(REGISTRY, newline="", encoding="utf-8") as f:
        companies = list(csv.DictReader(f))

    total_new = 0
    reached, failed = 0, 0
    todo = []
    for c in companies:
        name, ats, ident = (c["company_name"].strip(), c["ats"].strip().lower(),
                            c["identifier"].strip())
        if ident.lower() in BLOCKLIST:        # aggregators / re-posters, never fetch
            continue
        if ats not in ADAPTERS:
            print(f"[skip] {name}: unknown ats '{ats}'")
            continue
        todo.append((name, ats, ident))
    print(f"Collecting India jobs posted in the last {days} day(s) from {len(todo)} boards...\n")

    # Boards are fetched in parallel; everything touching jobs.db stays on this
    # thread, one board at a time.
    fetcher = Fetcher()
    pools = {a: ThreadPoolExecutor(PER_ATS) for a in ADAPTERS}
    futures = {pools[x[1]].submit(fetcher.fetch, *x): x for x in todo}
    for fut in as_completed(list(futures)):
        name, ats, ident = futures.pop(fut)   # pop: frees the board's data afterwards
        status, jobs = fut.result()
        if status == "fail":
            failed += 1
        if jobs is None:
            continue
        reached += 1

        # iCIMS lists carry no date: get it (and the description) per job, cached
        opened = icims_fill(cur, jobs) if ats == "icims" else 0
        if ats == "successfactors":
            sf_fill(cur, ident, jobs)

        recent = [j for j in jobs if j["posted_at"] and j["posted_at"] > cutoff]

        # SmartRecruiters' list feed has no description: fetch it for recent
        # jobs (once per job) so the filter can read the years asked for.
        fetched = 0
        if ats == "smartrecruiters":
            for j in recent:
                uid = f'{j["ats"]}:{j["job_id"]}'
                row = cur.execute("SELECT description FROM jobs WHERE uid=?", (uid,)).fetchone()
                if row and row[0]:
                    continue                     # already have it
                j["description"] = sr_description(ident, j["job_id"])
                fetched += 1
                time.sleep(0.3)

        new = 0
        for j in recent:
            uid = f'{j["ats"]}:{j["job_id"]}'
            cur.execute(
                """INSERT OR IGNORE INTO jobs
                   (uid, company, ats, source_id, job_id, title, location_raw,
                    city, remote_india, posted_at, url, description, first_seen)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (uid, j["company"], j["ats"], j["source_id"], j["job_id"],
                 j["title"], j["location_raw"], j["city"], j["remote_india"],
                 j["posted_at"].isoformat(), j["url"], j["description"],
                 datetime.now(timezone.utc).isoformat()))
            if cur.rowcount == 1:
                new += 1
            elif j["description"]:
                # job was stored earlier without a description - fill it in
                cur.execute("UPDATE jobs SET description=? WHERE uid=? "
                            "AND (description IS NULL OR description='')",
                            (j["description"], uid))
        con.commit()
        total_new += new
        extra = (f" desc_fetched={fetched}" if ats == "smartrecruiters"
                 else f" pages_opened={opened}" if ats == "icims" else "")
        print(f"[ok]  {name:<14} {ats:<15} india={len(jobs):<4} "
              f"recent={len(recent):<4} new={new}{extra}")
    for p in pools.values():
        p.shutdown()

    # export the current last-3-day India table for easy viewing
    cur.execute(
        """SELECT company, title, city, location_raw, remote_india, posted_at, url
           FROM jobs WHERE posted_at > ? ORDER BY posted_at DESC""",
        (cutoff.isoformat(),))
    rows = cur.fetchall()
    with open(EXPORT, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["company", "title", "city", "location_raw",
                    "remote_india", "posted_at", "url"])
        w.writerows(rows)

    print(f"\nNew jobs stored this run : {total_new}")
    print(f"Jobs in last {days} day(s)    : {len(rows)}")
    print(f"Exported to              : {EXPORT.name}")
    print(f"Database                 : {DB.name}")
    con.close()
    # short note for run.log (daily.py adds it to the "[ok] collect" line)
    note = f"{reached} of {len(todo)} boards reached"
    if failed:
        note += f", {failed} failed"
    missed = len(todo) - reached - failed
    if missed:
        note += f", stopped early - no internet, {missed} skipped"
    if fetcher.pauses:
        note += f", internet dropped {fetcher.pauses}x"
    print(note)
    return note

if __name__ == "__main__":
    main()
