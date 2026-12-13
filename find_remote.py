"""
Find job boards of remote-first companies and add the ones that hire from India / the world.

Sources: the remoteintech.company directory (github.com/remoteintech/remote-jobs) and
yanirs/established-remote. For each company the careers page is opened and searched for a
link to a platform the collector can read (Greenhouse, Lever, Ashby, Workable,
SmartRecruiters, Rippling). A board is kept when at least one job is open to India or
the world ("Worldwide", "Remote - APAC", ...). Staffing / consulting names are skipped.

Run:  python find_remote.py            (writes remote_boards_found.csv, adds nothing)
      python find_remote.py --add      (also adds the new boards to companies.csv)
      python find_remote.py --add --any   (also keeps readable boards with no India/world job open now)
"""

import csv, io, re, sys, time, zipfile, urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
import collect
from boards import load_registry

OUT   = BASE / "remote_boards_found.csv"
RISKY = re.compile(r"(agency|staffing|recruit|talent|consult|outsourc|manpower|test|demo|sandbox)", re.I)
UA    = {"User-Agent": "personal-job-search/0.1 (individual use)"}

ATS_LINKS = [
    ("greenhouse",      re.compile(r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_board\?for=)?([A-Za-z0-9_-]+)", re.I)),
    ("lever",           re.compile(r"jobs\.(?:eu\.)?lever\.co/([A-Za-z0-9_-]+)", re.I)),
    ("ashby",           re.compile(r"jobs\.ashbyhq\.com/([A-Za-z0-9_.%-]+)", re.I)),
    ("workable",        re.compile(r"apply\.workable\.com/([A-Za-z0-9_-]+)", re.I)),
    ("smartrecruiters", re.compile(r"(?:jobs|careers)\.smartrecruiters\.com/([A-Za-z0-9_-]+)", re.I)),
    ("rippling",        re.compile(r"ats\.rippling\.com/([A-Za-z0-9_-]+)", re.I)),
]
SKIP_IDS = {"embed", "jobs", "careers", "api", "v1", "boards", "company", "static", "assets"}

def fetch(url, timeout=15):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read(1_500_000).decode("utf-8", "replace")

def companies():
    """(name, [urls to look at]) from the two lists."""
    out = {}
    data = urllib.request.urlopen(urllib.request.Request(
        "https://github.com/remoteintech/remote-jobs/archive/refs/heads/main.zip", headers=UA), timeout=120).read()
    z = zipfile.ZipFile(io.BytesIO(data))
    for n in z.namelist():
        if "/src/companies/" not in n or not n.endswith(".md"):
            continue
        t = z.read(n).decode("utf-8", "replace")
        name = re.search(r'^title:\s*"?(.*?)"?\s*$', t, re.M)
        site = re.search(r"^website:\s*(\S+)", t, re.M)
        apply_ = re.search(r"## How to apply\s+(\S+)", t)
        urls = [u for u in (apply_.group(1) if apply_ else "", site.group(1) if site else "") if u.startswith("http")]
        if name and urls:
            out[name.group(1).strip()] = urls
    try:
        md = fetch("https://raw.githubusercontent.com/yanirs/established-remote/master/README.md", 30)
        for line in md.splitlines():
            if line.count("|") >= 4:
                cells = [c.strip() for c in line.split("|")]
                nm = re.sub(r"[\[\]]|\(.*?\)", "", cells[0]).strip()
                urls = re.findall(r"\((https?://[^)]+)\)", line)
                if nm and urls and not nm.startswith("-") and nm != "Company":
                    out.setdefault(nm, [])
                    out[nm] += [u for u in urls if u not in out[nm]]
    except Exception as e:
        print("established-remote list skipped:", e)
    return out

def find_board(urls):
    seen = set()
    pages = []
    for u in urls[:3]:
        pages.append(u)
        base = re.match(r"https?://[^/]+", u)
        if base:
            pages += [base.group(0) + "/careers", base.group(0) + "/jobs"]
    for p in dict.fromkeys(pages):
        text = p
        try:
            text += " " + fetch(p)
        except Exception:
            pass
        for ats, rx in ATS_LINKS:
            for m in rx.finditer(text):
                ident = m.group(1)
                if ident.lower() in SKIP_IDS or (ats, ident.lower()) in seen:
                    continue
                seen.add((ats, ident.lower()))
                return ats, ident
    return None

def check(item):
    name, urls = item
    try:
        hit = find_board(urls)
        if not hit:
            return name, None, 0, 0
        ats, ident = hit
        jobs = collect.ADAPTERS[ats](name, ident)
        from filter_jobs import classify_title
        good = sum(1 for j in jobs if classify_title(j["title"])[0] != "reject")
        return name, hit, len(jobs), good
    except Exception:
        return name, None, 0, 0

ANY = "--any" in sys.argv

def main():
    add = "--add" in sys.argv
    comp = companies()
    rows, seen = load_registry()
    print(f"{len(comp)} remote companies listed")
    found = []
    with ThreadPoolExecutor(8) as ex:
        for n, (name, hit, jobs, good) in enumerate(ex.map(check, comp.items()), 1):
            # --any: keep a readable board even with no India/world job open right now, but only
            # when the board name looks like the company (the careers page can link a partner's board)
            nm, idn = re.sub(r"[^a-z0-9]", "", name.lower()), re.sub(r"[^a-z0-9]", "", hit[1].lower()) if hit else ""
            same = bool(hit) and len(nm) >= 3 and (nm[:4] in idn or idn[:4] in nm)
            if hit and (jobs > 0 or (ANY and same)) and (hit[0], hit[1].lower()) not in seen and not RISKY.search(name):
                found.append((name, hit[0], hit[1], jobs, good))
            if n % 100 == 0:
                print(f"  {n} checked, {len(found)} boards with open-to-India/world jobs", flush=True)
    found.sort(key=lambda r: -r[4])
    with open(OUT, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["company", "ats", "identifier", "open_jobs", "title_matches"])
        w.writerows(found)
    print(f"{len(found)} new boards -> {OUT.name}")
    if add and found:
        for name, ats, ident, jobs, good in found:
            rows.append(dict(company_name=name, ats=ats, identifier=ident))
        with open(BASE / "companies.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=["company_name", "ats", "identifier"])
            w.writeheader()
            w.writerows(rows)
        print(f"added {len(found)} to companies.csv")

if __name__ == "__main__":
    main()
