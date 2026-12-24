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

import csv, json, random, sqlite3, re, html, socket, sys, threading, time
import urllib.request, urllib.error, http.cookiejar, zlib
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
WORKDAY_WORKERS = 3
COLLECT_MAX_MIN = 60         # stop starting new boards after this; the rest are tried next run
NET_HOSTS = [("boards-api.greenhouse.io", 443), ("api.lever.co", 443)]

# India cities we care about (brief). Chennai is listed but not a target city.
INDIA_CITIES = {
    "bengaluru": "Bengaluru", "bangalore": "Bengaluru", "banglore": "Bengaluru",
    "mumbai": "Mumbai", "hyderabad": "Hyderabad", "pune": "Pune",
    "gurugram": "Gurugram", "gurgaon": "Gurugram",
    "noida": "Noida", "delhi": "Delhi", "new delhi": "Delhi",
    "chennai": "Chennai", "kolkata": "Kolkata", "ahmedabad": "Ahmedabad",
}
# Workday-style site codes such as "IND-BLR-Divyasree Technopolis" (LSEG and others):
# an "IND-" prefix means India; the short code after it is the city.
IND_PREFIX = re.compile(r"(?:^|[\s,;|(])ind[-_\s]+([a-z]{3})?", re.I)
IND_CODES = {"blr": "Bengaluru", "ban": "Bengaluru", "bng": "Bengaluru", "hyd": "Hyderabad",
             "bom": "Mumbai", "mum": "Mumbai", "pnq": "Pune", "pun": "Pune",
             "maa": "Chennai", "chn": "Chennai", "che": "Chennai", "del": "Delhi",
             "ggn": "Gurugram", "gur": "Gurugram", "noi": "Noida", "ccu": "Kolkata",
             "kol": "Kolkata", "amd": "Ahmedabad"}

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

_REGION = r"(?:global(?:ly)?|apac|asia(?:[\s-]pacific)?|international|anywhere|worldwide|world[\s-]?wide)"
OPEN_REMOTE = re.compile(
    r"\bworld[\s-]?wide\b|\banywhere\s+in\s+the\s+world\b|\bwork\s+from\s+anywhere\b|\bglobal\s+remote\b"
    r"|\bremote\b[^a-z0-9]{0,6}(?:[\w&]+[\s,/]+){0,3}?" + _REGION + r"\b"
    r"|\b" + _REGION + r"\b[^a-z0-9]{0,6}(?:[\w&]+[\s,/]+){0,3}?remote\b"
    r"|\bremote\b.{0,12}\banywhere\b", re.I)
# "Remote - APAC (excluding India)", "Worldwide excluding ..." and the like
CLOSED_REMOTE = re.compile(r"\b(?:excluding|except|not\s+open|outside\s+of)\b|\bus\s+only\b|\busa\s+only\b", re.I)

# Also wanted: Belgium and Austria (jobs there count as a first-choice place, like an
# Indian city). "Vienna, VA" is in the US, so it is not matched.
ABROAD = {
    "Belgium": re.compile(r"\bbelgium\b|\bbelgi[eë]\b|\bbrussels\b|\bbruxelles\b|\bantwerp\b|\bghent\b|\bleuven\b|\bli[eè]ge\b|\bmechelen\b|\bzaventem\b", re.I),
    "Austria": re.compile(r"\baustria\b|\b[oö]sterreich\b|\bvienna(?!,?\s*(?:va|virginia)\b)|\bwien\b|\bgraz\b|\blinz\b|\bsalzburg\b|\binnsbruck\b|\bklagenfurt\b", re.I),
}
ABROAD_CODES = {"be": "Belgium", "at": "Austria", "belgium": "Belgium", "austria": "Austria"}

def abroad_country(loc, country=None):
    c = ABROAD_CODES.get(str(country or "").strip().lower())
    if c:
        return c
    for name, rx in ABROAD.items():
        if rx.search(loc or ""):
            return name
    return None

def india_info(location_str, country=None):
    """Return (is_india, normalized_city, is_remote_india)."""
    loc = (location_str or "").lower()
    if re.search(r"\b(?:excluding|except|not\s+open\s+to|outside)\b[^;|]{0,30}\bindia\b", loc):
        return False, None, False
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
    m = IND_PREFIX.search(loc)
    if m:
        is_india = True
        city = city or IND_CODES.get((m.group(1) or "").lower())
    remote_india = is_india and ("remote" in loc)
    if not is_india:
        ab = abroad_country(loc, country)
        if ab:
            return True, ab, False
    # Remote jobs open to the world or the region count as remote India: "Worldwide",
    # "Anywhere in the world", "Remote - Global / APAC / Asia / International".
    # A place alone ("Singapore, APAC") or a country-only remote ("Remote - US") does not.
    if not is_india and OPEN_REMOTE.search(loc) and not CLOSED_REMOTE.search(loc):
        return True, None, True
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
    for cc in ("in", "be", "at"):          # India, Belgium, Austria
        out += _smartrecruiters_country(company, ident, cc)
    return out

def _smartrecruiters_country(company, ident, cc):
    out = []
    offset, limit = 0, 100
    while True:
        data = json.loads(get(
            f"https://api.smartrecruiters.com/v1/companies/{ident}/postings"
            f"?country={cc}&limit={limit}&offset={offset}"))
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

# Workday sites set session cookies (__cf_bm, PLAY_SESSION ...) and expect them
# back, as any browser or HTTP client with a cookie store does. Without them the
# job list is often answered with a Cloudflare 429; on 23 Dec 2026, 5 of 5 such
# lists answered 200 once the cookies they had set were sent back. One cookie
# store per Workday host; nothing else about the request changes.
_wd_openers, _wd_openers_lock = {}, threading.Lock()

def wd_open(req):
    host = urllib.parse.urlsplit(req.full_url).netloc
    with _wd_openers_lock:
        op = _wd_openers.get(host)
        if op is None:
            jar = http.cookiejar.CookieJar()
            op = _wd_openers[host] = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
            op.jar = jar
    with op.open(req, timeout=TIMEOUT) as r:
        return r.read().decode("utf-8", "replace")

def wd_cookies(base):
    op = _wd_openers.get(urllib.parse.urlsplit(base).netloc)
    return len(op.jar) if op else 0

def wd_get(url):
    return wd_open(urllib.request.Request(url, headers=UA))

def post_json(url, body):
    return wd_open(urllib.request.Request(url, data=json.dumps(body).encode(),
                                          headers=dict(UA, **{"Content-Type": "application/json",
                                                              "Accept": "application/json"})))

# Workday jobs whose description is already stored (filled in by main()), so it
# is not fetched again every run.
WD_HAVE_DESC = set()

def wd_worth_detail(title):
    from filter_jobs import worth_reading
    return worth_reading(title)

def wd_age_days(text):
    t = (text or "").lower()
    if "today" in t:
        return 0
    if "yesterday" in t:
        return 1
    m = re.search(r"(\d+)\+?\s*days? ago", t)
    return int(m.group(1)) if m else None

# Workday sits behind Cloudflare. Its 429 on job-detail calls is usually not a
# rate limit but a bot check ("Cf-Mitigated: challenge", an HTML page asking for
# JavaScript). Sleeping and retrying does not clear it, and the check is not
# bypassed here: a challenged host is simply left alone for a while and its
# descriptions are tried again in a later run.
WD_CHALLENGE_PAUSE = 20 * 60          # seconds to leave a challenged host alone
_wd_challenged = {}                   # host -> time.time() when challenged

def is_challenge(e):
    return e.code == 429 and (e.headers.get("Cf-Mitigated") or "").lower() == "challenge"

def wd_detail(base, tenant, site, path):
    """The job's own record, or None (None also when Cloudflare challenges us)."""
    if time.time() - _wd_challenged.get(base, 0) < WD_CHALLENGE_PAUSE:
        return None
    for wait in (4, None):                # a plain rate limit (no challenge) gets one short retry
        try:
            return json.loads(wd_get(f"{base}/wday/cxs/{tenant}/{site}{path}")).get("jobPostingInfo") or {}
        except urllib.error.HTTPError as e:
            if is_challenge(e):
                _wd_challenged[base] = time.time()
                return None
            if e.code != 429 or wait is None:
                return None
            time.sleep(wait)
        except Exception:
            return None
    return None

def wd_description(url):
    """Full description of a Workday job from its public page link, or ''."""
    m = re.match(r"(https://([\w-]+)\.(wd\d+)\.myworkdayjobs\.com)/(?:[a-z]{2}-[A-Z]{2}/)?([^/]+)(/job/.+)$", url or "")
    if not m:
        return ""
    base, tenant, _, site, path = m.groups()
    info = wd_detail(base, tenant, site, path)
    return plain((info or {}).get("jobDescription", ""))

def workday(company, ident):
    out, seen = [], set()
    for term in ("India", "Belgium", "Austria"):
        for j in _workday_term(company, ident, term):
            if j["job_id"] not in seen:
                seen.add(j["job_id"])
                out.append(j)
        time.sleep(1.0)
    return out

def _workday_term(company, ident, term):
    hostpart, site = ident.split("/", 1)
    tenant, wd = hostpart.split(".", 1)
    base = f"https://{tenant}.{wd}.myworkdayjobs.com"
    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    out, offset = [], 0
    while offset < WD_MAX_JOBS:
        resent = False
        for wait in (0, 20, 45, 90):          # Workday answers 429 when asked too fast: back off
            time.sleep(wait)
            try:
                data = json.loads(post_json(f"{base}/wday/cxs/{tenant}/{site}/jobs",
                                            {"appliedFacets": {}, "limit": 20, "offset": offset,
                                             "searchText": term}))
                break
            except urllib.error.HTTPError as e:
                if is_challenge(e) and not resent and wd_cookies(base):
                    # the 429 set the site's session cookies: send the same request
                    # once more with them (the challenge itself is not answered)
                    resent = True
                    time.sleep(2)
                    try:
                        data = json.loads(post_json(f"{base}/wday/cxs/{tenant}/{site}/jobs",
                                                    {"appliedFacets": {}, "limit": 20, "offset": offset,
                                                     "searchText": term}))
                        break
                    except urllib.error.HTTPError as e2:
                        e = e2
                if e.code != 429 or wait == 90 or is_challenge(e):
                    raise e                       # a bot check does not clear by waiting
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
            if f"workday:{str(jid)}" in WD_HAVE_DESC:
                if many:
                    continue                      # stored earlier with its full record: nothing to add
            elif (age is not None and age <= WD_DETAIL_DAYS
                    and wd_worth_detail(j.get("title", ""))):   # only jobs whose text can matter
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

def ora_detail(api, site, rid):
    """A requisition's full record, or None. One retry: a single failed call used to
    leave the job with only its one-line summary, so the filter judged it by title."""
    for attempt in (1, 2):
        try:
            return json.loads(get(f'{api}/recruitingCEJobRequisitionDetails?onlyData=true'
                                  f'&finder=ById;Id="{rid}",siteNumber={site}'))["items"][0]
        except Exception:
            if attempt == 1:
                time.sleep(2)
    return None

def ora_text(d):
    return plain(" ".join(d.get(k) or "" for k in (
        "ExternalDescriptionStr", "ExternalResponsibilitiesStr", "ExternalQualificationsStr")))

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
                d = ora_detail(api, site, rid)
                if d:
                    desc = ora_text(d) or desc
                    posted = to_utc(d.get("ExternalPostedStartDate")) or posted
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

# ---------------------------------------------------------------- Rippling
# ats.rippling.com/<identifier>/jobs. The list feed has titles and locations
# but no dates, so each India job's own page is opened (its __NEXT_DATA__ holds
# createdOn and the description). A posting listed for several locations is
# repeated in the feed, so ids are de-duplicated.
RIP_MAX_DETAIL = 60

def _rip_find(node, key):
    """First value for `key` anywhere inside parsed JSON."""
    if isinstance(node, dict):
        if key in node and not isinstance(node[key], (dict, list)):
            return node[key]
        for v in node.values():
            r = _rip_find(v, key)
            if r is not None:
                return r
    elif isinstance(node, list):
        for v in node:
            r = _rip_find(v, key)
            if r is not None:
                return r
    return None

def rippling(company, ident):
    jobs, page = {}, 0
    while page < 40:
        data = json.loads(get(f"https://ats.rippling.com/api/v2/board/{ident}/jobs?page={page}&pageSize=100"))
        for j in data.get("items", []):
            locs = j.get("locations") or []
            text = "; ".join(l.get("name", "") for l in locs)
            is_in, city, rem = india_info(text, next((l.get("countryCode") for l in locs
                                                      if str(l.get("countryCode")).upper() == "IN"), None))
            if not is_in:
                continue
            e = jobs.setdefault(j["id"], dict(j, _text=text, _city=city,
                                              _rem=rem or any(l.get("workplaceType") == "REMOTE" for l in locs)))
        page += 1
        if page >= int(data.get("totalPages") or 0):
            break
        time.sleep(0.3)
    out = []
    # open a job's page only if its title could pass the title filter
    from filter_jobs import classify_title
    keep = [(jid, j) for jid, j in jobs.items() if classify_title(j.get("name", ""))[0] != "reject"]
    for jid, j in keep[:RIP_MAX_DETAIL]:
        url = j.get("url") or f"https://ats.rippling.com/{ident}/jobs/{jid}"
        posted, desc = None, ""
        try:
            page_html = get(url)
            m = re.search(r'"createdOn":"(\d{4}-[^"]+)"', page_html)
            posted = to_utc(m.group(1)) if m else None
            m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page_html, re.S)
            nd = json.loads(m.group(1)) if m else {}
            d = _rip_find(nd, "role")
            desc = plain(d if isinstance(d, str) else "")
        except Exception:
            pass
        out.append(dict(company=company, ats="rippling", source_id=ident, job_id=str(jid),
                        title=j.get("name", ""), location_raw=j["_text"], city=j["_city"],
                        remote_india=int(bool(j["_rem"])), posted_at=posted, url=url, description=desc))
        time.sleep(0.3)
    return out

# ---------------------------------------------------------------- Eightfold
# Career sites built on Eightfold's "PCSX" portal (HSBC, ...). identifier =
# "<portal host>/<domain>", e.g. "portal.careers.hsbc.com/hsbc.com". The list
# feed has titles, locations and a creation time; a job's full text and posted
# time come from its detail call, made only for titles that could pass the filter.
EF_PAGE, EF_MAX_PAGES, EF_MAX_DETAIL = 10, 60, 80    # the feed returns 10 per page whatever "num" says

def eightfold(company, ident):
    from filter_jobs import classify_title
    host, domain = ident.split("/", 1)
    base = f"https://{host}/api"
    jobs, start, legacy = {}, 0, True
    for _ in range(EF_MAX_PAGES):
        # Some tenants (Vodafone) close the older apply/v2 feed: HTTP 403 "Not authorized
        # for PCSX". Those are read from /api/pcsx/search, which lists the same jobs.
        try:
            if legacy:
                data = json.loads(get(f"{base}/apply/v2/jobs?domain={domain}&location=India&start={start}"
                                      f"&num={EF_PAGE}&sort_by=timestamp"))
            else:
                data = (json.loads(get(f"{base}/pcsx/search?domain={domain}&query=&location=India"
                                       f"&start={start}&sort_by=timestamp")).get("data") or {})
        except urllib.error.HTTPError as e:
            if legacy and start == 0 and e.code == 403:
                legacy = False
                continue
            raise
        pos = data.get("positions") or []
        for p in pos:
            if not legacy:                      # same field names the rest of this adapter reads
                p.setdefault("t_create", p.get("postedTs") or p.get("creationTs"))
                rel = p.get("positionUrl") or ""
                p.setdefault("canonicalPositionUrl", f"https://{host}{rel}" if rel.startswith("/") else rel)
                p.setdefault("work_location_option", p.get("workLocationOption"))
            jobs[str(p.get("id"))] = p
        start += len(pos)
        if not pos or start >= int(data.get("count") or 0):
            break
        time.sleep(0.3)
    out = []
    keep, rest = [], []
    for jid, p in jobs.items():
        text = "; ".join(p.get("locations") or [p.get("location", "")]) if isinstance(p.get("locations"), list) \
            else str(p.get("location", ""))
        is_in, city, rem = india_info(text + " " + str(p.get("location", "")))
        if is_in:
            # titles that fit come first; the others still get their text read (up to the cap)
            # because the filter judges by description first and a title can hide the work.
            (keep if classify_title(p.get("name", ""))[0] != "reject" else rest).append((jid, p, text, city, rem))
    for jid, p, text, city, rem in (keep + rest)[:EF_MAX_DETAIL]:
        secs = lambda v: to_utc(int(v) * 1000) if str(v).isdigit() else None   # feed gives epoch seconds
        posted, desc = secs(p.get("t_create")), ""
        try:
            d = (json.loads(get(f"{base}/pcsx/position_details?position_id={jid}&domain={domain}")).get("data") or {})
            desc = plain(d.get("jobDescription", ""))
            posted = secs(d.get("postedTs")) or secs(d.get("creationTs")) or posted
        except Exception:
            pass
        out.append(dict(company=company, ats="eightfold", source_id=ident, job_id=jid,
                        title=p.get("name", ""), location_raw=str(p.get("location", "")), city=city,
                        remote_india=int(bool(rem) or p.get("work_location_option") == "remote"),
                        posted_at=posted,
                        url=p.get("canonicalPositionUrl") or f"https://{host}/careers/job/{jid}",
                        description=desc))
        time.sleep(0.3)
    return out

# ---------------------------------------------------------------- Google Careers
# google.com/about/careers has no JSON API, but its results page carries the job
# list as data inside the page (title, locations, full text, a timestamp), and
# the site can be searched by keyword and sorted by date. A few role keywords
# are searched (India only); each result page holds ~20 jobs. identifier is
# only a label ("google").
GOOGLE_QUERIES = ["Product Manager", "Product Operations", "Program Manager", "Technical Program Manager",
                  "Product Owner", "Business Operations", "Strategy and Operations", "AI Product"]
GOOGLE_PAGES   = 3

def googlecareers(company, ident):
    from filter_jobs import classify_title
    seen, out = set(), []
    for q in GOOGLE_QUERIES:
        for page in range(1, GOOGLE_PAGES + 1):
            url = ("https://www.google.com/about/careers/applications/jobs/results/?location=India"
                   f"&q={quote(chr(34) + q + chr(34))}&sort_by=date&page={page}")
            m = re.search(r"AF_initDataCallback\(\{key: 'ds:1'.*?data:(.*?), sideChannel", get(url), re.S)
            try:
                rows = json.loads(m.group(1))[0] if m else []
            except Exception:
                rows = []
            if not rows:
                break
            for r in rows:
                jid, title = str(r[0]), r[1] or ""
                if jid in seen or classify_title(title)[0] == "reject":
                    continue
                seen.add(jid)
                locs = r[9] if len(r) > 9 and r[9] else []
                text = "; ".join(l[0] for l in locs if l and l[0])
                if not any(len(l) > 5 and l[5] == "IN" for l in locs):
                    continue
                is_in, city, rem = india_info(text, "IN")
                parts = [(r[i][1] if len(r) > i and r[i] and len(r[i]) > 1 and r[i][1] else "") for i in (3, 4, 10, 19)]
                ts = r[12][0] if len(r) > 12 and r[12] else None
                out.append(dict(company=company, ats="googlecareers", source_id=ident, job_id=jid,
                                title=title, location_raw=text, city=city, remote_india=int(rem),
                                posted_at=to_utc(int(ts) * 1000) if ts else None,
                                url=f"https://www.google.com/about/careers/applications/jobs/results/{jid}",
                                description=plain(" ".join(parts))))
            time.sleep(0.6)
    return out

# ---------------------------------------------------------------- RMK feed
# SuccessFactors "Recruiting Marketing" career sites (Standard Chartered, ...)
# publish every open job, worldwide, in one feed at <host>/sitemap1.xml: title
# "Role (City, CC)", full text, link, id and an expiry date. The expiry always
# rolls 30 days ahead, so it says nothing about age; there is no posted date and
# sf_fill() gives a job the day it was first seen instead (as for SuccessFactors).
# identifier = the career-site host, e.g. "jobs.standardchartered.com".

def rmkfeed(company, ident):
    xml = get(f"https://{ident}/sitemap1.xml")
    out = []
    for it in re.findall(r"<item>.*?</item>", xml, re.S):
        def tag(t):
            m = re.search(rf"<{t}[^>]*>(.*?)</{t}>", it, re.S)
            return html.unescape(m.group(1).strip()) if m else ""
        title, loc = tag("title"), tag("g:location")
        in_india = bool(re.search(r"(?:^|,\s*)IN$|\bIndia\b", loc))
        cc = re.search(r",\s*(BE|AT)$", loc)
        if not in_india and not cc and not abroad_country(loc):
            continue
        desc = tag("description")
        desc = re.sub(r"^<!\[CDATA\[|\]\]>$", "", desc)
        is_in, city, rem = india_info(loc, "IN" if in_india else (cc.group(1) if cc else None))
        out.append(dict(company=company, ats="rmkfeed", source_id=ident, job_id=tag("g:id") or tag("guid"),
                        title=re.sub(r"\s*\([^()]*,\s*(?:IN|BE|AT)\)\s*$", "", title).strip(),
                        location_raw=loc, city=city, remote_india=int(rem), posted_at=None,   # filled by sf_fill
                        url=tag("link"), description=plain(html.unescape(desc))))
    return out

# ---------------------------------------------------------------- Atlassian
# Atlassian's own careers page loads every job (worldwide) from one public JSON list.
# It has only an "updated" stamp, not a posting date, so sf_fill() dates by first sight.
# identifier = anything (e.g. "atlassian").

def atlassian(company, ident):
    out = []
    for j in json.loads(get("https://www.atlassian.com/endpoint/careers/listings")):
        locs = j.get("locations") or []
        text = "; ".join(locs)
        is_in, city, rem = india_info(text)
        if not is_in:
            continue
        url = j.get("applyUrl") or (j.get("portalJobPost") or {}).get("portalUrl", "")
        out.append(dict(company=company, ats="atlassian", source_id=ident, job_id=str(j["id"]),
                        title=j.get("title", ""), location_raw=text, city=city, remote_india=int(rem),
                        posted_at=None, url=url,
                        description=plain(" ".join(str(j.get(k) or "") for k in ("overview", "responsibilities", "qualifications")))))
    return out

# ---------------------------------------------------------------- Goldman Sachs
# higher.gs.com (the India careers page) searches through a public GraphQL service.
# No posting date -> sf_fill(). identifier = anything (e.g. "goldmansachs").

GS_API = "https://api-higher.gs.com/gateway/api/v1/graphql"
GS_QUERY = ("query GetRoles($searchQueryInput: RoleSearchQueryInput!) { roleSearch(searchQueryInput: $searchQueryInput) "
            "{ totalCount items { roleId jobTitle corporateTitle jobFunction division locations { city country } "
            "externalSource { sourceId } descriptionHtml } } }")

def goldman(company, ident):
    out, page = [], 0
    while page < 20:
        body = {"operationName": "GetRoles", "query": GS_QUERY, "variables": {"searchQueryInput": {
            "page": {"pageSize": 100, "pageNumber": page}, "sort": {"sortStrategy": "POSTED_DATE", "sortOrder": "DESC"},
            "filters": [], "experiences": ["EARLY_CAREER", "PROFESSIONAL"], "searchTerm": ""}}}
        data = json.loads(post_json(GS_API, body))
        res = (data.get("data") or {}).get("roleSearch")
        if not res:
            raise RuntimeError("Goldman search gave no data")
        for j in res.get("items") or []:
            locs = [l for l in (j.get("locations") or []) if (l.get("country") or "").lower() in ("india", "belgium", "austria")]
            if not locs:
                continue
            text = "; ".join(f'{l.get("city") or ""}, {l.get("country")}' for l in locs)
            is_in, city, rem = india_info(text)
            sid = (j.get("externalSource") or {}).get("sourceId") or j["roleId"]
            out.append(dict(company=company, ats="goldman", source_id=ident, job_id=str(j["roleId"]),
                            title=j.get("jobTitle", ""), location_raw=text, city=city, remote_india=int(rem),
                            posted_at=None, url=f"https://higher.gs.com/roles/{sid}",
                            description=plain(j.get("descriptionHtml") or "")))
        page += 1
        if page * 100 >= int(res.get("totalCount") or 0) or not res.get("items"):
            break
        time.sleep(0.5)
    return out

# ---------------------------------------------------------------- SAP
# jobs.sap.com lists every job in a sitemap (url + last-changed) but not where it is.
# Only jobs whose title could pass the title filter are opened, to read the place and
# posting date from the page's JSON-LD. identifier = "jobs.sap.com".

SAP_MAX_DETAIL = 150

def sap(company, ident):
    from filter_jobs import classify_title
    xml = get(f"https://{ident}/en/jobs/sitemap.xml")
    cands = []
    for u in re.findall(r"<loc>(https://[^<]+/jobs/(\d+)/([^/<]+)/?)</loc>", xml):
        title = u[2].replace("-", " ")
        if classify_title(title)[0] != "reject":
            cands.append(u)
    out = []
    for url, jid, slug in cands[:SAP_MAX_DETAIL]:
        try:
            page = get(url)
            ld = re.search(r'<script type="application/ld\+json">(.*?)</script>', page, re.S)
            d = json.loads(ld.group(1)) if ld else {}
            if isinstance(d, list):
                d = d[0] if d else {}
            locs = d.get("jobLocation") or []
            if isinstance(locs, dict):
                locs = [locs]
            text = "; ".join(f'{(l.get("address") or {}).get("addressLocality", "")}, {(l.get("address") or {}).get("addressCountry", "")}' for l in locs)
            is_in, city, rem = india_info(text, next(((l.get("address") or {}).get("addressCountry") for l in locs
                                                    if str((l.get("address") or {}).get("addressCountry")).upper() in ("IN", "IND", "INDIA")), None))
            if not is_in:
                continue
            out.append(dict(company=company, ats="sap", source_id=ident, job_id=jid,
                            title=html.unescape(d.get("title") or slug.replace("-", " ")), location_raw=text, city=city,
                            remote_india=int(rem), posted_at=to_utc(d.get("datePosted")), url=url,
                            description=plain(html.unescape(d.get("description") or ""))))
        except Exception:
            pass
        time.sleep(0.3)
    return out

# ---------------------------------------------------------------- Radancy / TalentBrew
# Career sites such as jobs.intuit.com. The result list is JSON holding HTML; each job's
# web address starts with its city. Only Indian cities are kept. No posting date -> sf_fill().
# identifier = site host, e.g. "jobs.intuit.com".

RADANCY_PAGE = 30
RADANCY_MAX_DETAIL = 60

def radancy(company, ident):
    from filter_jobs import classify_title
    found, page = [], 1
    while page <= 30:
        url = (f"https://{ident}/search-jobs/results?ActiveFacetID=0&CurrentPage={page}&RecordsPerPage={RADANCY_PAGE}"
               "&Distance=50&RadiusUnitType=0&Keywords=&Location=India&ShowRadius=False&IsPagination=False&FacetType=0"
               "&SearchResultsModuleName=Search+Results&SearchFiltersModuleName=Search+Filters&SortCriteria=0&SortDirection=0&SearchType=5")
        req = urllib.request.Request(url, headers=dict(UA, **{"X-Requested-With": "XMLHttpRequest"}))
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            res = json.loads(r.read().decode("utf-8", "replace")).get("results", "")
        items = re.findall(r'<a href="(/job/([^/"]+)/[^"]*)"[^>]*>\s*<h2>(.*?)</h2>\s*<span class="job-location">(.*?)</span>', res, re.S)
        for href, cslug, title, loc in items:
            city = INDIA_CITIES.get(cslug.replace("-", " "))
            if city:
                found.append((href, html.unescape(title.strip()), city, html.unescape(loc.strip())))
        m = re.search(r'data-total-pages="(\d+)"', res)
        if not items or page >= int(m.group(1) if m else 1):
            break
        page += 1
        time.sleep(0.4)
    out = []
    for n, (href, title, city, loc) in enumerate(found):
        desc = ""
        if n < RADANCY_MAX_DETAIL and classify_title(title)[0] != "reject":
            try:
                pg = get(f"https://{ident}{href}")
                m = re.search(r'<div class="ats-description[^>]*>(.*?)</div>\s*<', pg, re.S) or re.search(r'<article.*?</article>', pg, re.S)
                desc = plain(m.group(1) if m and m.groups() else (m.group(0) if m else ""))
            except Exception:
                pass
            time.sleep(0.3)
        out.append(dict(company=company, ats="radancy", source_id=ident, job_id=href.rsplit("/", 1)[-1],
                        title=title, location_raw=f"{city}, India", city=city, remote_india=0,
                        posted_at=None, url=f"https://{ident}{href}", description=desc))
    return out

ADAPTERS = {
    "atlassian": atlassian, "goldman": goldman, "sap": sap, "radancy": radancy,
    "rmkfeed": rmkfeed,
    "googlecareers": googlecareers,
    "eightfold": eightfold,
    "greenhouse": greenhouse, "lever": lever,
    "ashby": ashby, "smartrecruiters": smartrecruiters,
    "icims": icims, "successfactors": successfactors,
    "workable": workable, "workday": workday, "oracle": oracle,
    "rippling": rippling,
}

# ---------------------------------------------------------------- fetching
def utc_stamp():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def fail_details(e):
    """What a failed HTTP answer said, for the log: when, which URL, and the
    headers that tell a Cloudflare challenge (Cf-Mitigated) from a rate limit
    (Retry-After)."""
    h = e.headers or {}
    url = getattr(e, "url", None) or getattr(e, "filename", "") or ""
    return (f"at={utc_stamp()} url={url} server={h.get('Server') or '-'} "
            f"cf-mitigated={h.get('Cf-Mitigated') or '-'} retry-after={h.get('Retry-After') or '-'} "
            f"cf-ray={h.get('Cf-Ray') or '-'}")

# Workday boards are split between the two runs of a weekday (Mon-Fri have a
# 07:30 and a 15:30 run): each run asks half the Workday sites, so each site is
# asked half as often. The 22 Dec morning run after a quiet night reached 395 of
# 398; busier runs lost 118-334 to 429s. Saturday and Sunday have one run, which
# takes every board. A board that failed or was not reached is retried in the
# next run whatever its half. --all-workday turns the split off.
WD_RETRY_FILE = BASE / "workday_retry.json"

def workday_half(ident):
    return zlib.crc32(ident.lower().encode()) % 2

def workday_plan(now=None):
    """None = every Workday board this run, else the half (0 or 1) to take."""
    now = now or datetime.now()
    if "--all-workday" in sys.argv or now.weekday() >= 5:
        return None
    return 0 if now.hour < 12 else 1

def load_workday_retry():
    try:
        return set(json.loads(WD_RETRY_FILE.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return set()

class Fetcher:
    """Fetches boards in parallel. If the internet drops, every worker waits at
    the same gate; still down after OUTAGE_WAIT_MIN -> the rest are skipped."""
    def __init__(self):
        self.gate, self.stopped, self.pauses = threading.Lock(), False, 0
        self.deadline = time.time() + COLLECT_MAX_MIN * 60
        self.timed_out = 0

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
            if time.time() > self.deadline:
                self.timed_out += 1
                return "skipped", None
            try:
                jobs = ADAPTERS[ats](name, ident)
                time.sleep(BOARD_PAUSE)
                return "ok", jobs
            except urllib.error.HTTPError as e:
                if e.code in (429, 500, 502, 503, 504) and attempt < 3:
                    time.sleep(5 * attempt)
                    continue
                print(f"[fail] {name:<14} {ats}:{ident}  HTTP {e.code}  {fail_details(e)}")
                return "fail", None
            except Exception as e:
                if network_error(e) and attempt < 3:
                    if not self.back_online(name):
                        return "skipped", None
                    time.sleep(2 * attempt)
                    continue
                print(f"[fail] {name:<14} {ats}:{ident}  {e}  at={utc_stamp()}")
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

BACKFILL_MAX_JOBS, BACKFILL_MAX_MIN, BACKFILL_DAYS = 250, 15, 7

def backfill_oracle(con):
    """Oracle jobs whose detail call failed at collection keep only a one-line summary.
    Fetch the full text now so the filter and the agent do not judge them by title."""
    rows = con.execute(
        "SELECT uid, source_id, job_id FROM jobs WHERE ats='oracle' AND length(coalesce(description,''))<300 "
        "AND posted_at > ? ORDER BY posted_at DESC LIMIT 150",
        ((datetime.now(timezone.utc) - timedelta(days=BACKFILL_DAYS)).isoformat(),)).fetchall()
    filled = 0
    for uid, ident, rid in rows:
        host, site = ident.split("/", 1)
        d = ora_detail(f"https://{host}/hcmRestApi/resources/latest", site, rid)
        text = ora_text(d) if d else ""
        if len(text) >= 300:
            con.execute("UPDATE jobs SET description=? WHERE uid=?", (text, uid))
            con.commit()
            filled += 1
        time.sleep(0.3)
    if rows:
        print(f"[ok]  Oracle descriptions filled later: {filled} of {len(rows)} missing")

def backfill_workday(con):
    """Workday often throttles the first description fetch (429). Retry it later
    for recent jobs still without text, newest first, so the description-first
    filter can see jobs whose title alone looks unrelated."""
    rows = con.execute(
        "SELECT uid, url, title FROM jobs WHERE ats='workday' AND length(coalesce(description,''))<300 "
        "AND posted_at > ? ORDER BY posted_at DESC",
        ((datetime.now(timezone.utc) - timedelta(days=BACKFILL_DAYS)).isoformat(),)).fetchall()
    # only jobs whose text can change the filter's answer (see filter_jobs.worth_reading)
    rows = [(uid, url) for uid, url, title in rows if wd_worth_detail(title)][:BACKFILL_MAX_JOBS]
    if not rows:
        return
    stop_at, filled, strikes = time.time() + BACKFILL_MAX_MIN * 60, 0, {}
    for uid, url in rows:
        if time.time() > stop_at:
            break
        host = (re.match(r"https://([\w-]+)\.", url or "") or [None, ""])[1]
        if strikes.get(host, 0) >= 2:                 # this company is throttling us: next run
            continue
        text = wd_description(url)
        if len(text) >= 300:
            con.execute("UPDATE jobs SET description=? WHERE uid=?", (text, uid))
            con.commit()
            filled += 1
            strikes[host] = 0
        else:
            strikes[host] = strikes.get(host, 0) + 1
        time.sleep(1.0)
    print(f"[ok]  Workday descriptions filled later: {filled} of {len(rows)} missing")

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

    half, retry = workday_plan(), load_workday_retry()
    if half is not None:
        n_wd = sum(a == "workday" for _, a, _ in todo)
        todo = [x for x in todo if x[1] != "workday" or workday_half(x[2]) == half or x[2] in retry]
        print(f"Workday: half {half} of the boards this run, plus {len(retry)} left over from the last run "
              f"({sum(a == 'workday' for _, a, _ in todo)} of {n_wd})")
    WD_HAVE_DESC.update(u for (u,) in cur.execute(
        "SELECT uid FROM jobs WHERE ats='workday' AND length(coalesce(description,''))>=300"))
    wd_missed = set()
    random.shuffle(todo)                      # if time runs out, a different set is skipped each run
    print(f"Collecting India jobs posted in the last {days} day(s) from {len(todo)} boards "
          f"(stops starting new boards after {COLLECT_MAX_MIN} min)...\n")

    # Boards are fetched in parallel; everything touching jobs.db stays on this
    # thread, one board at a time.
    fetcher = Fetcher()
    pools = {a: ThreadPoolExecutor(WORKDAY_WORKERS if a == "workday" else PER_ATS) for a in ADAPTERS}   # Workday is touchy
    futures = {pools[x[1]].submit(fetcher.fetch, *x): x for x in todo}
    for fut in as_completed(list(futures)):
        name, ats, ident = futures.pop(fut)   # pop: frees the board's data afterwards
        status, jobs = fut.result()
        if status == "fail":
            failed += 1
        if ats == "workday" and status != "ok":
            wd_missed.add(ident)
        if jobs is None:
            continue
        reached += 1

        # iCIMS lists carry no date: get it (and the description) per job, cached
        opened = icims_fill(cur, jobs) if ats == "icims" else 0
        if ats in ("successfactors", "rmkfeed", "atlassian", "goldman", "radancy"):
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
    # failed, timed out or skipped in an outage: all asked again next run
    WD_RETRY_FILE.write_text(json.dumps(sorted(wd_missed)), encoding="utf-8")
    print(f"[ok]  Workday boards to retry next run: {len(wd_missed)}")
    if fetcher.timed_out:
        print(f"[time] {fetcher.timed_out} board(s) not reached in {COLLECT_MAX_MIN} min - tried again next run")
    backfill_oracle(con)
    backfill_workday(con)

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
