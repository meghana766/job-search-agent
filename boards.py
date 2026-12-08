"""
Board helpers used by find_boards.py: read a company's board from a job URL,
name it, and load the companies already known (or removed).
"""

import csv, re
from pathlib import Path
from urllib.parse import parse_qs, urlparse, unquote

BASE      = Path(__file__).resolve().parent
REGISTRY  = BASE / "companies.csv"
PRUNED    = BASE / "pruned.csv"      # written by audit.py --prune

# host -> ats name
HOSTS = {
    "boards.greenhouse.io":      "greenhouse",
    "job-boards.greenhouse.io":  "greenhouse",
    "jobs.lever.co":             "lever",
    "jobs.ashbyhq.com":          "ashby",
    "jobs.smartrecruiters.com":  "smartrecruiters",
    "careers.smartrecruiters.com":"smartrecruiters",
    "apply.workable.com":        "workable",
}
# path segments that are never a company slug
NOT_SLUGS = {"embed", "jobs", "job", "o", "", "careers", "search", "api", "j", "static", "assets", "en", "en-us"}

# Aggregators, recruiters and test boards: never added to the registry
# (official company boards only). The list itself lives in collect.py.
from collect import BLOCKLIST

def extract(url):
    """Return (ats, slug) from an ATS job URL, or None."""
    try:
        p = urlparse(url.strip())
    except Exception:
        return None
    host = p.netloc.lower()
    # iCIMS: every company has its own sub-domain, e.g. in-careers-seismic.icims.com
    if host.endswith(".icims.com"):
        slug = host[: -len(".icims.com")]
        if ("/jobs" not in p.path or not slug or "." in slug
                or slug in ("www", "icims", "careers", "jobs") or slug in BLOCKLIST):
            return None
        return "icims", slug
    # SuccessFactors: career2.successfactors.eu/career?company=<code>
    if re.fullmatch(r"career[\w-]*\.(?:successfactors\.(?:com|eu|cn)|sapsf\.(?:com|eu|cn))", host):
        code = (parse_qs(p.query).get("company") or [""])[0].strip()
        if not re.fullmatch(r"[\w.\-]{2,60}", code):
            return None
        return "successfactors", f"{host}/{code}"
    parts = [seg for seg in p.path.split("/") if seg]
    # Workday: <tenant>.wd5.myworkdayjobs.com/[en-US/]<site>/...  -> "tenant.wd5/site"
    m = re.fullmatch(r"([a-z0-9][a-z0-9-]*)\.(wd\d+)\.myworkdayjobs\.com", host)
    if m:
        if parts[:1] == ["wday"] and len(parts) > 3:      # API-style link: /wday/cxs/tenant/site/...
            parts = parts[3:]
        if parts and re.fullmatch(r"[a-z]{2}(?:-[A-Za-z]{2,4})?", parts[0]):
            parts = parts[1:]                              # language prefix
        site = unquote(parts[0]) if parts else ""
        if (not re.fullmatch(r"[\w\-]{2,80}", site) or site.lower() in NOT_SLUGS | {"login", "wday", "userhome", "robots", "sitemap"}
                or m.group(1) in BLOCKLIST):
            return None
        return "workday", f"{m.group(1)}.{m.group(2)}/{site}"
    # Oracle Recruiting Cloud: <pod>.fa.<region>.oraclecloud.com/hcmUI/CandidateExperience/en/sites/<SITE>
    m = re.fullmatch(r"([a-z0-9]+)\.fa\.([a-z0-9-]+)\.oraclecloud\.com", host)
    if m:
        if "sites" not in parts or parts.index("sites") + 1 >= len(parts):
            return None
        site = unquote(parts[parts.index("sites") + 1])
        if not re.fullmatch(r"[\w.\-]{2,60}", site) or m.group(1) in BLOCKLIST:
            return None
        return "oracle", f"{host}/{site}"
    ats = HOSTS.get(host)
    if not ats:
        return None
    if not parts:
        return None
    # keep original case (Ashby slugs can be case-sensitive); decode %20 etc.
    slug = unquote(parts[0])
    # greenhouse embed URLs look like /embed/job_board?for=slug
    if slug.lower() == "embed":
        m = re.search(r"[?&]for=([^&]+)", url)
        if not m:
            return None
        slug = unquote(m.group(1))
    if slug.lower() in NOT_SLUGS or slug.lower() in BLOCKLIST or len(slug) < 2 or " " in slug:
        return None
    return ats, slug

def _icims_name(slug):
    """Readable company name from an iCIMS portal sub-domain:
    'in-careers-seismic' -> 'Seismic', 'careersintl-hireright1' -> 'Hireright'."""
    s = slug.lower()
    s = re.sub(r'^(?:(?:in|us|uk|eu|emea|apac|intl|global|external|ext|jobs?|careers?'
               r'|careersintl|incareers|globalcareers)-)+', '', s)
    s = re.sub(r'(?:-(?:careers?|jobs?|intl|india|apac))+$', '', s)
    s = re.sub(r'\d+$', '', s)
    return (s or slug).replace("-", " ").title()

def board_name(ats, slug):
    """Readable company name for a new board."""
    if ats == "icims":
        return _icims_name(slug)
    if ats == "successfactors":
        return re.sub(r"(?:PROD|PRD|P)?\d*$", "", slug.split("/", 1)[1]).title() or slug
    if ats == "workday":
        return slug.split(".", 1)[0].replace("-", " ").replace("_", " ").title()
    if ats == "oracle":
        return slug.split(".", 1)[0].title()
    return slug.replace("-", " ").replace("_", " ").title()

def load_registry():
    rows = []
    seen = set()
    if REGISTRY.exists():
        with open(REGISTRY, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                key = (r["ats"].strip().lower(), r["identifier"].strip().lower())
                seen.add(key)
                rows.append(r)
    # companies removed by `audit.py --prune` (dead / no India jobs): never re-add
    if PRUNED.exists():
        with open(PRUNED, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                seen.add((r["ats"].strip().lower(), r["identifier"].strip().lower()))
    return rows, seen
