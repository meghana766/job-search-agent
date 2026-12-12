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
    try:
        verdict = vet_companies.vet(cands)
    except Exception as e:
        print(f"AI vetting skipped: {type(e).__name__}: {e}")
        verdict = {}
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

if __name__ == "__main__":
    main()
