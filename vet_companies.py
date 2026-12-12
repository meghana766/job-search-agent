"""
AI vetting of new company boards, and resolving the wanted_companies.txt list.

1. vet():  the board finder marks boards "add" / "review" by rules alone. Here the
   AI reads each new company (name, platform, a few India job titles) and says
   whether it fits the brief: a global capability centre (GCC), bank / insurer /
   asset manager / financial data firm, enterprise SaaS, AI or fintech product
   company, or an established product-led company - and NOT staffing, IT-services,
   consulting, sales-led or purely transactional businesses.
   Companies are sent 12 to a call (about 150 tokens each), at most VET_MAX per run,
   and answers are remembered in vetted.json so a company is never asked twice.
   If there is no GROQ_API_KEY, or today's token allowance is short, the rules
   decide alone (same as before).

2. resolve_wanted():  wanted_companies.txt holds company names you want covered.
   One per line. Optional hint:  Name | workday:tenant.wd5/Site  (also oracle:,
   rmkfeed:, greenhouse:, lever:, ashby:, smartrecruiters:, workable:).
   With a hint the board is tested and added. Without one, the usual board
   names for the company are tried on Greenhouse / Lever / Ashby /
   SmartRecruiters / Workable. Found lines are moved to wanted_found.csv.

Run:  python vet_companies.py        (dry run on new_boards_review.csv: prints, adds nothing)
"""

import csv, json, os, re, sys, time, urllib.error
from pathlib import Path

BASE   = Path(__file__).resolve().parent
CACHE  = BASE / "vetted.json"
WANTED = BASE / "wanted_companies.txt"
FOUND  = BASE / "wanted_found.csv"

VET_MAX      = 150      # companies asked about per run
BATCH        = 12       # companies per AI call
VET_TOKENS   = 40_000   # most tokens one run may use
KEEP_FOR_JOBS = 60_000  # tokens left untouched for the job agent that day

SYSTEM = (
    "You vet employers for a job seeker in India. For each numbered company answer with a JSON "
    'array only, one object each: {"n":1,"fit":"yes|unsure|no","type":"gcc|bfsi|saas|ai|fintech|product|other",'
    '"why":"max 10 words"}.\n'
    "fit=yes: an established, real employer that is a foreign-origin multinational with an India "
    "centre (GCC), a bank / insurer / asset manager / rating agency / financial data or risk firm, "
    "an enterprise SaaS or B2B software company, an AI or fintech infrastructure company, or a "
    "product-led company with its own product, strategy and business-operations teams.\n"
    "fit=no: staffing, recruiting, consulting, IT services, BPO or outsourcing; sales-led or purely "
    "transactional businesses; schools, hospitals, retailers, manufacturers; test or tiny boards; "
    "or you cannot tell what the company is.\n"
    "fit=unsure: a real company that fits only partly. Use your own knowledge of the company; "
    "the job titles are only a hint."
)

def _load():
    try:
        return json.loads(CACHE.read_text(encoding="utf-8"))
    except Exception:
        return {}

def _ask(model, con, lines):
    """One batch -> list of dicts. Raises on any API problem (caller falls back to rules)."""
    import agent
    body = {"model": agent.MODEL, "temperature": 0, "max_completion_tokens": 1800,
            "messages": [{"role": "system", "content": SYSTEM},
                         {"role": "user", "content": "\n".join(f"{i}. {l}" for i, l in enumerate(lines, 1))}]}
    if "gpt-oss" in agent.MODEL:
        body["reasoning_effort"] = "low"
    guess = len(json.dumps(body)) // 4 + 700
    model.pace(guess)
    data = model.post(body)
    n = (data.get("usage") or {}).get("total_tokens") or guess
    model.recent.append((time.time(), n))
    con.execute("INSERT INTO usage VALUES (?,?)", (agent.now().isoformat(), n))
    con.commit()
    text = data["choices"][0]["message"].get("content") or ""
    m = re.search(r"\[.*\]", text, re.S)
    return (json.loads(m.group(0)) if m else []), n

def vet(rows, log=print):
    """rows: finder rows (dicts with company_name, ats, identifier, india_jobs, matching_titles,
    examples). Returns {(ats, identifier.lower()): "yes"|"unsure"|"no"} for the rows it could judge."""
    import agent
    key = os.environ.get("GROQ_API_KEY", "").strip()
    cache = _load()
    out = {}
    todo = []
    for r in rows:
        k = f'{r["ats"]}|{r["identifier"]}'.lower()
        if k in cache:
            out[(r["ats"].lower(), r["identifier"].lower())] = cache[k]["fit"]
        else:
            todo.append(r)
    todo = todo[:VET_MAX]
    if not key or not todo:
        if not key:
            log("vet: no GROQ_API_KEY - rules decide alone")
        return out
    con = agent.open_db()
    model = agent.Model(con, key)
    spent = 0
    try:
        for i in range(0, len(todo), BATCH):
            if (agent.used_tokens(con) + 2500 > agent.TOKENS_PER_DAY - KEEP_FOR_JOBS) or spent >= VET_TOKENS:
                log(f"vet: stopping at {i} of {len(todo)} (token allowance)")
                break
            chunk = todo[i:i + BATCH]
            lines = [f'{r["company_name"]} (job board: {r["ats"]}/{r["identifier"].split("/")[0]}; '
                     f'{r["india_jobs"]} India openings; sample titles: {(r.get("examples") or "")[:110]})'
                     for r in chunk]
            try:
                answers, n = _ask(model, con, lines)
            except (urllib.error.URLError, OSError, ValueError, KeyError, IndexError) as e:
                log(f"vet: AI unavailable ({type(e).__name__}) - rules decide for the rest")
                break
            spent += n
            for a in answers:
                try:
                    r = chunk[int(a["n"]) - 1]
                    fit = str(a["fit"]).lower()
                    if fit not in ("yes", "unsure", "no"):
                        continue
                except (KeyError, ValueError, IndexError, TypeError):
                    continue
                k = f'{r["ats"]}|{r["identifier"]}'.lower()
                cache[k] = {"company": r["company_name"], "fit": fit, "type": a.get("type", ""), "why": str(a.get("why", ""))[:80]}
                out[(r["ats"].lower(), r["identifier"].lower())] = fit
            CACHE.write_text(json.dumps(cache, indent=1), encoding="utf-8")
        log(f"vet: {spent} tokens used for {sum(1 for r in todo if (r['ats'].lower(), r['identifier'].lower()) in out)} companies")
    finally:
        con.close()
    return out

# ------------------------------------------------------------------ wanted list
def _slugs(name):
    base = re.sub(r"[^a-z0-9 ]", "", name.lower().replace("&", " and ")).strip()
    base = re.sub(r"\b(inc|llc|ltd|limited|corp|corporation|plc|group|the)\b", "", base).strip()
    words = base.split()
    return list(dict.fromkeys(["".join(words), "-".join(words)]))

def resolve_wanted(log=print, dry=False):
    """Try to turn wanted_companies.txt names into boards; add the ones found
    (dry=True only reports them)."""
    import collect
    from boards import load_registry
    if not WANTED.exists():
        return 0
    lines = WANTED.read_text(encoding="utf-8").splitlines()
    rows, seen = load_registry()
    keep, found = [], []
    for line in lines:
        s = line.strip()
        if not s or s.startswith("#"):
            keep.append(line); continue
        name, _, hint = (p.strip() for p in s.partition("|"))
        tries = []
        if ":" in hint:
            a, _, i = hint.partition(":"); tries = [(a.strip().lower(), i.strip())]
        else:
            tries = [(a, sl) for sl in _slugs(name) for a in ("greenhouse", "lever", "ashby", "smartrecruiters", "workable")]
        hit = None
        for ats, ident in tries:
            if ats not in collect.ADAPTERS:
                continue
            if (ats, ident.lower()) in seen:
                hit = (ats, ident, -1); break
            try:
                jobs = collect.ADAPTERS[ats](name, ident)
            except Exception:
                jobs = []
            if jobs:
                hit = (ats, ident, len(jobs)); break
            time.sleep(0.4)
        if hit and hit[2] != -1:
            rows.append(dict(company_name=name, ats=hit[0], identifier=hit[1])); seen.add((hit[0], hit[1].lower()))
            found.append((name, hit[0], hit[1], hit[2])); log(f"wanted: {name} -> {hit[0]}:{hit[1]} ({hit[2]} India jobs)")
        elif hit:
            log(f"wanted: {name} is already on the list")
        else:
            keep.append(line)
    if found and not dry:
        tmp = BASE / "companies.tmp"
        with open(tmp, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=["company_name", "ats", "identifier"]); w.writeheader(); w.writerows(rows)
        os.replace(tmp, BASE / "companies.csv")
        new = not FOUND.exists()
        with open(FOUND, "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if new: w.writerow(["company", "ats", "identifier", "india_jobs", "found_on"])
            for n, a, i, c in found: w.writerow([n, a, i, c, time.strftime("%Y-%m-%d")])
        WANTED.write_text("\n".join(keep) + "\n", encoding="utf-8")
    return len(found)

if __name__ == "__main__":
    import find_boards
    with open(find_boards.REVIEW, newline="", encoding="utf-8-sig") as f:
        rows = [r for r in csv.DictReader(f) if r["decision"] in ("add", "review")]
    n = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 24
    sample = rows[:n]
    res = vet(sample)
    cache = _load()
    for r in sample:
        c = cache.get(f'{r["ats"]}|{r["identifier"]}'.lower(), {})
        print(f'{c.get("fit", "-"):<7} {c.get("type", ""):<8} {r["company_name"][:28]:<28} {r["ats"]:<14} {c.get("why", "")}')
