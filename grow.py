"""
Scheduled company growth: run the board finder, then add the best new boards.

Rows the finder marked "add" are added, boards with matching titles first, at
most MAX_ADD per run, so the twice-daily collect doesn't suddenly get too slow.
"review" and "skip" rows are never added, nor are names that look like
recruiters, consultancies or test boards.
companies.csv is copied to companies_before_grow.csv first.

Run:  python grow.py              (the scheduled task adds --log-file)
"""

import csv, re, shutil, sys
from pathlib import Path

BASE    = Path(__file__).resolve().parent
MAX_ADD = 150
RISKY   = re.compile(r"(agency|internal|staffing|recruit|talent|consult|outsourc|manpower|hr-?solution|test|demo|sandbox)", re.I)

if "--log-file" in sys.argv:     # pythonw has no console to print to
    sys.stdout = sys.stderr = open(BASE / "grow.log", "a", encoding="utf-8", buffering=1)

import collect, find_boards
from boards import load_registry

def main():
    print("===== grow start", __import__("datetime").datetime.now().isoformat(timespec="seconds"))
    if not collect.online():
        collect.wait_for_internet()
    if not collect.online():
        print("no internet - skipped")
        return
    sys.argv = [sys.argv[0]]
    import vet_companies
    try:
        vet_companies.resolve_wanted()          # names in wanted_companies.txt
    except Exception as e:
        print(f"wanted list: {type(e).__name__}: {e}")
    find_boards.main()

    _, seen = load_registry()
    with open(find_boards.REVIEW, newline="", encoding="utf-8-sig") as f:
        cands = [r for r in csv.DictReader(f)
                 if r["decision"] in ("add", "review") and not r["reason"].startswith("same name")
                 and not RISKY.search(r["company_name"] + " " + r["identifier"])
                 and (r["ats"].lower(), r["identifier"].lower()) not in seen]
    # The AI reads each company (cached, ~110 tokens each) and says whether it fits the
    # brief. "no" is dropped; a rules "review" board needs a "yes"; with no AI answer
    # (no key, token allowance short) the rules decide alone, as before.
    # Boards added earlier without an AI check (token allowance was short that day)
    # stay on the list, marked in companies_added.csv; they are checked first now.
    backlog = unchecked_backlog()
    if backlog:
        print(f"backlog: {len(backlog)} board(s) added earlier without an AI check")
    try:
        verdict = vet_companies.vet(backlog + cands)
    except Exception as e:
        print(f"AI vetting skipped: {type(e).__name__}: {e}")
        verdict = {}
    log_checked(backlog, verdict)
    best = []
    for r in cands:
        v = verdict.get((r["ats"].lower(), r["identifier"].lower()))
        if v == "no" or (r["decision"] == "review" and v != "yes"):
            continue
        r["decision"] = "add"
        best.append((0 if v == "yes" else 1, r))
    best = [r for _, r in sorted(best, key=lambda x: x[0])][:MAX_ADD]   # stable: finder order kept inside each group
    print(f"AI-checked: {sum(1 for v in verdict.values())} | to add: {len(best)}")
    if not best:
        print("nothing new to add")
        return
    shutil.copy2(find_boards.REGISTRY, BASE / "companies_before_grow.csv")
    picked = BASE / "grow_added.csv"        # what the latest run added
    with open(picked, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=find_boards.FIELDS)
        w.writeheader()
        w.writerows(best)
    review, find_boards.REVIEW = find_boards.REVIEW, picked
    try:
        find_boards.add()
    finally:
        find_boards.REVIEW = review
    log_added(best, verdict)

ADDED_LOG = BASE / "companies_added.csv"     # every board ever added, one row each
ADDED_FIELDS = ["added_on", "action", "source", "company_name", "ats", "identifier",
                "india_jobs", "matching_titles", "ai_check"]

def log_added(rows, verdict, source="grow", when=None):
    """Append the boards just added to companies_added.csv (kept, never rewritten)."""
    import datetime
    when = when or datetime.datetime.now().isoformat(timespec="minutes")
    new = not ADDED_LOG.exists()
    with open(ADDED_LOG, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=ADDED_FIELDS)
        if new:
            w.writeheader()
        for r in rows:
            v = verdict.get((r["ats"].lower(), r["identifier"].lower()))
            w.writerow(dict(added_on=when, action="added", source=source, company_name=r["company_name"],
                            ats=r["ats"], identifier=r["identifier"], india_jobs=r.get("india_jobs", ""),
                            matching_titles=r.get("matching_titles", ""),
                            ai_check=v or "not AI-checked"))
    print(f"logged {len(rows)} to {ADDED_LOG.name}")

def _log_rows():
    if not ADDED_LOG.exists():
        return []
    with open(ADDED_LOG, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))

def unchecked_backlog():
    """Boards on the list that were added without an AI check and still have none
    (no later ai_checked row). Returned as finder-style rows for vet()."""
    state = {}
    for r in _log_rows():
        k = (r["ats"].lower(), r["identifier"].lower())
        if r["action"] == "removed":
            state.pop(k, None)
        elif r["action"] == "added" or r["action"] == "ai_checked":
            state[k] = r
    _, seen = load_registry()
    titles = _board_titles()
    out = []
    for k, r in state.items():
        # hand-added boards were chosen on purpose: not sent to the AI
        if r["ai_check"] != "not AI-checked" or r["source"] == "manual" or k not in seen:
            continue
        out.append(dict(company_name=r["company_name"], ats=r["ats"], identifier=r["identifier"],
                        india_jobs=r["india_jobs"] or "?", examples=titles.get(k, "")))
    return out

def _board_titles():
    """(ats, identifier) -> a few India job titles seen by the board finder."""
    try:
        cache = find_boards.load_cache()
    except Exception:
        return {}
    out = {}
    for key, r in cache.get("checked", {}).items():
        b = cache.get("boards", {}).get(key)
        if b and r.get("india"):
            out[(b[0].lower(), b[1].lower())] = " | ".join(r.get("good") or r.get("titles") or [])
    return out

def log_checked(rows, verdict):
    """Record the AI's answer for backlog boards (a new row; earlier rows are kept)."""
    import datetime
    when = datetime.datetime.now().isoformat(timespec="minutes")
    done = [(r, verdict[(r["ats"].lower(), r["identifier"].lower())]) for r in rows
            if (r["ats"].lower(), r["identifier"].lower()) in verdict]
    if not done:
        return
    with open(ADDED_LOG, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=ADDED_FIELDS)
        for r, v in done:
            w.writerow(dict(added_on=when, action="ai_checked", source="grow backlog",
                            company_name=r["company_name"], ats=r["ats"], identifier=r["identifier"],
                            india_jobs=r["india_jobs"], ai_check=v))
    n = {v: sum(1 for _, x in done if x == v) for v in ("yes", "unsure", "no")}
    print(f"backlog checked: {len(done)} (yes {n['yes']}, unsure {n['unsure']}, no {n['no']}) - "
          f"all stay on the list; 'no' ones are marked in {ADDED_LOG.name}")

if __name__ == "__main__":
    main()
