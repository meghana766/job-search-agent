"""
Bulk board finder - finds company job boards in Common Crawl (a free public
index of the web) instead of searching for them one by one.

  python find_boards.py            # read the index, check new boards for India
                                   # jobs, write new_boards_review.csv
  python find_boards.py --add      # add the rows marked "add" in that file to
                                   # companies.csv (nothing is added before this)

It never touches companies.csv without --add. In new_boards_review.csv, change
the "decision" column (add / review / skip) first if you disagree with it.
Everything read or checked is kept in find_boards_cache.json, so a run that gets
interrupted carries on where it stopped. Delete that file for a fresh start.
"""

import csv, json, os, re, sys, time
import urllib.error, urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import quote

import collect
from collect import ADAPTERS, BLOCKLIST, UA, get, india_info
from boards import board_name, extract, load_registry
from filter_jobs import classify_title

try:
    sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
except Exception:
    pass

BASE     = Path(__file__).resolve().parent
CACHE    = BASE / "find_boards_cache.json"
REVIEW   = BASE / "new_boards_review.csv"
REGISTRY = BASE / "companies.csv"
CRAWLS   = 2          # how many of the latest Common Crawl indexes to read
INDEX_PAUSE = 1.5     # seconds between index requests

TARGETS = [
    "boards.greenhouse.io/*", "job-boards.greenhouse.io/*", "jobs.lever.co/*",
    "jobs.ashbyhq.com/*", "jobs.smartrecruiters.com/*", "careers.smartrecruiters.com/*",
    "*.icims.com", "*.successfactors.eu", "*.successfactors.com",
    "*.sapsf.com", "*.sapsf.eu",
    "career2.successfactors.eu/*", "career2.successfactors.com/*",
    "apply.workable.com/*", "*.myworkdayjobs.com/*", "*.oraclecloud.com/hcmUI/*",
]

# wording that suggests a recruiter, or a board that isn't a real employer
CLIENT = re.compile(r"(this role is for one of our clients|for one of our clients|"
                    r"hiring for our client|our client is (?:a|an|looking|seeking|hiring)|"
                    r"(?:for|with) our reputed client|client company\s*:|on behalf of our client)", re.I)
AGENCY = re.compile(r"(staffing|recruit|talent|manpower|placement|consultanc|headhunt|hrsolution"
                    r"|hr-solution|outsourc|jobsfor|hiring|search-?group)", re.I)
TESTY  = re.compile(r"(test|demo|sandbox|sample|dummy|training|^dev\d*$|staging)", re.I)

# ---------------------------------------------------------------- cache
def load_cache():
    if CACHE.exists():
        return json.loads(CACHE.read_text(encoding="utf-8"))
    return {"pages": {}, "boards": {}, "checked": {}}

def save_cache(c):
    tmp = CACHE.with_suffix(".tmp")
    tmp.write_text(json.dumps(c), encoding="utf-8")
    os.replace(tmp, CACHE)

# ---------------------------------------------------------------- index
def index_get(url, tries=5):
    """Index responses; the index is often busy, so wait and try again."""
    err = None
    for a in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=120) as r:
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return ""                       # nothing captured for this address
            err = e
        except Exception as e:
            err = e
        time.sleep(6 * (a + 1))
    print(f"  [index fail] {err}  {url[-90:]}")
    return None

def read_index(cache):
    info = index_get("https://index.commoncrawl.org/collinfo.json")
    if not info:
        print("Common Crawl's index can't be reached - using what's cached.")
        return 1
    failed = 0
    for col in json.loads(info)[:CRAWLS]:
        for tg in TARGETS:
            base = f"{col['cdx-api']}?url={quote(tg, safe='*/.')}&output=json"
            key = f"{col['id']}|{tg}"
            n = cache["pages"].get(key + "|n")
            if n is None:
                txt = index_get(base + "&showNumPages=true")
                time.sleep(INDEX_PAUSE)
                if txt is None:
                    failed += 1
                    continue
                try:
                    n = json.loads(txt)["pages"] if txt.strip() else 0
                except Exception:
                    n = 0
                cache["pages"][key + "|n"] = n
            for p in range(n):
                if cache["pages"].get(f"{key}|{p}"):
                    continue
                txt = index_get(f"{base}&fl=url&page={p}")
                time.sleep(INDEX_PAUSE)
                if txt is None:
                    failed += 1
                    continue
                for ln in txt.splitlines():
                    try:
                        hit = extract(json.loads(ln)["url"])
                    except Exception:
                        continue
                    if hit:
                        cache["boards"].setdefault(f"{hit[0]}|{hit[1].lower()}", list(hit))
                cache["pages"][f"{key}|{p}"] = 1
                save_cache(cache)
            print(f"{col['id']}  {tg:<32} pages={n:<3} boards so far={len(cache['boards'])}")
    return failed

# ---------------------------------------------------------------- checking
def quick_india(ats, slug):
    """Cheap India check for Greenhouse (its full list is heavy). Others: None."""
    if ats != "greenhouse":
        return None
    data = json.loads(get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs"))
    return sum(india_info((j.get("location") or {}).get("name", ""))[0] for j in data.get("jobs", []))

SLOW = {"workday", "workable", "oracle"}

def light_jobs(ats, slug):
    """A quick look at the first results of Workday and Oracle boards (their full
    read takes minutes). Same job dicts as the real collectors, without text."""
    jobs = []
    if ats == "workday":
        hostpart, site = slug.split("/", 1)
        tenant, wd = hostpart.split(".", 1)
        base = f"https://{tenant}.{wd}.myworkdayjobs.com"
        for off in (0, 20):
            data = json.loads(collect.post_json(
                f"{base}/wday/cxs/{tenant}/{site}/jobs",
                {"appliedFacets": {}, "limit": 20, "offset": off, "searchText": "India"}))
            for j in data.get("jobPostings") or []:
                loc = j.get("locationsText", "") or ""
                if india_info(loc)[0] or re.fullmatch(r"\d+ locations?", loc.strip(), re.I):
                    jobs.append(dict(title=j.get("title", ""), city=loc, description="",
                                     job_id=j.get("externalPath", ""), url=f"{base}/{site}{j.get('externalPath', '')}"))
            if len(data.get("jobPostings") or []) < 20:
                break
    else:                                                   # oracle
        host, site = slug.split("/", 1)
        data = json.loads(get(
            f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions?onlyData=true"
            f"&finder=findReqs;siteNumber={site},limit=40,offset=0,keyword=India"))
        for r in (data.get("items") or [{}])[0].get("requisitionList") or []:
            if india_info(r.get("PrimaryLocation") or "", r.get("PrimaryLocationCountry"))[0]:
                jobs.append(dict(title=r.get("Title", ""), city=r.get("PrimaryLocation"), description="",
                                 job_id=str(r.get("Id")),
                                 url=f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{r.get('Id')}"))
    return jobs

def check(ats, slug):
    """Look at one board. Returns a dict; status ok / dead / error."""
    if ats in SLOW:
        time.sleep(0.8)                      # these sites answer 429 when asked too fast
    for attempt in (1, 2, 3):
        try:
            if ats in ("workday", "oracle"):
                jobs = light_jobs(ats, slug)
                break
            if quick_india(ats, slug) == 0:
                return dict(status="ok", india=0)
            jobs = ADAPTERS[ats](slug, slug)
            break
        except urllib.error.HTTPError as e:
            if e.code in (400, 403, 404, 410, 422):
                return dict(status="dead", note=f"HTTP {e.code}")
            err = f"HTTP {e.code}"
        except RuntimeError as e:
            return dict(status="dead", note=str(e))
        except Exception as e:
            err = type(e).__name__
            if collect.network_error(e) and not collect.online():
                collect.wait_for_internet()
        time.sleep((8 if ats in SLOW else 4) * attempt)
    else:
        return dict(status="error", note=err)
    if not jobs:
        return dict(status="ok", india=0)
    texts = []
    for j in jobs[:6]:
        d = j["description"] or (collect.sr_description(slug, j["job_id"])
                                 if ats == "smartrecruiters" else "")
        texts.append(d)
    with_text = [x for x in texts if x]
    good = [j["title"] for j in jobs if classify_title(j["title"])[0] != "reject"]
    time.sleep(0.2)
    return dict(status="ok", india=len(jobs), matching=len(good),
                client=sum(bool(CLIENT.search(x)) for x in with_text), read=len(with_text),
                cities=len({j["city"] for j in jobs}),
                titles=[j["title"][:70] for j in jobs[:4]], good=[t[:70] for t in good[:3]],
                url=jobs[0]["url"])

def decide(ats, slug, r, known_names):
    key = slug.split("/")[-1].lower()
    if r.get("read") and r["client"] / r["read"] >= 0.5:
        return "skip", "posts jobs for client companies"
    if TESTY.search(key):
        return "review", "name looks like a test board"
    if AGENCY.search(key):
        return "review", "name looks like a recruiter"
    if r.get("client"):
        return "review", "some jobs mention a client company"
    if norm(board_name(ats, slug)) in known_names:
        return "review", "may already be on your list (same name)"
    return "add", ""

def norm(name):
    n = re.sub(r"[^a-z0-9]", "", name.lower())
    return re.sub(r"(?:inc|llc|ltd|limited|careers?|jobs|india|private|pvt|\d+)+$", "", n) or n

def check_all(cache, seen):
    todo = []
    for key, (ats, slug) in cache["boards"].items():
        if (ats, slug.lower()) in seen or slug.lower() in BLOCKLIST:
            continue
        old = cache["checked"].get(key)
        if old and old["status"] != "error":
            continue
        if ats == "workday" and "." in slug.split("/", 1)[-1]:
            continue                         # a file name, not a careers site
        todo.append((key, ats, slug))
    todo.sort(key=lambda t: {"workday": 0, "oracle": 1}.get(t[1], 2))   # richest first
    print(f"\nChecking {len(todo)} new boards for India jobs...")
    t0, done = time.time(), 0
    pools = {a: ThreadPoolExecutor(3 if a in SLOW else 4) for a in ADAPTERS}   # at a time per platform
    futs = {pools[a].submit(check, a, s): k for k, a, s in todo}
    for f in as_completed(list(futs)):
        k = futs.pop(f)
        try:
            cache["checked"][k] = f.result()
        except Exception as e:
            cache["checked"][k] = dict(status="error", note=type(e).__name__)
        done += 1
        if done % 100 == 0:
            save_cache(cache)
            n = sum(1 for x in cache["checked"].values() if x.get("india"))
            print(f"  {done}/{len(todo)} checked, {n} with India jobs, {int(time.time() - t0)}s")
    for p in pools.values():
        p.shutdown()
    save_cache(cache)

# ---------------------------------------------------------------- output
FIELDS = ["decision", "reason", "company_name", "ats", "identifier", "india_jobs",
          "matching_titles", "examples", "url"]

def write_review(cache, seen, rows):
    known = {norm(r["company_name"]) for r in rows}
    out = []
    for key, r in cache["checked"].items():
        ats, slug = cache["boards"][key]
        if (ats, slug.lower()) in seen or slug.lower() in BLOCKLIST or not r.get("india"):
            continue
        d, why = decide(ats, slug, r, known)
        out.append(dict(decision=d, reason=why, company_name=board_name(ats, slug), ats=ats,
                        identifier=slug, india_jobs=r["india"], matching_titles=r["matching"],
                        examples=" | ".join(r["good"] or r["titles"]), url=r["url"]))
    # the same employer found on two boards: keep the busiest, review the other
    first = {}
    for o in sorted(out, key=lambda o: -o["india_jobs"]):
        n = norm(o["company_name"])
        if o["decision"] == "add" and n in first:
            o["decision"], o["reason"] = "review", f"same name as {first[n]}"
        first.setdefault(n, f"{o['ats']}:{o['identifier']}")
    out.sort(key=lambda o: ({"add": 0, "review": 1, "skip": 2}[o["decision"]],
                            -o["matching_titles"], -o["india_jobs"]))
    with open(REVIEW, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(out)
    return out

def add():
    if not REVIEW.exists():
        print(f"{REVIEW.name} not found - run find_boards.py first.")
        return
    rows, seen = load_registry()
    before = len(rows)
    with open(REVIEW, newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            key = (r["ats"].strip().lower(), r["identifier"].strip().lower())
            if r["decision"].strip().lower() != "add" or key in seen or key[1] in BLOCKLIST:
                continue
            seen.add(key)
            rows.append({k: r[k] for k in ("company_name", "ats", "identifier")})
    tmp = REGISTRY.with_suffix(".tmp")
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["company_name", "ats", "identifier"])
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, REGISTRY)
    print(f"companies.csv: {before} -> {len(rows)} boards")

def main():
    if "--add" in sys.argv:
        return add()
    cache = load_cache()
    failed = read_index(cache)
    save_cache(cache)
    rows, seen = load_registry()
    print("Boards found:", dict(Counter(a for a, _ in cache["boards"].values())),
          f"| index requests that failed: {failed}")
    check_all(cache, seen)
    out = write_review(cache, seen, rows)
    st = Counter(r["status"] for r in cache["checked"].values())
    print(f"\nChecked: {dict(st)}")
    print("With India jobs:", dict(Counter(o["ats"] for o in out)))
    print("Decision:", dict(Counter(o["decision"] for o in out)))
    print(f"Written to {REVIEW.name} - look it over, then: python find_boards.py --add")

if __name__ == "__main__":
    main()
