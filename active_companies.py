"""
Lists only the companies that currently have India product openings.

Reads registry_audit.csv (made by audit.py), keeps rows with india_product > 0,
prints them best-first and writes active_companies.csv.

Run:  python audit.py              # first, to refresh registry_audit.csv
      python active_companies.py   # then this
      python active_companies.py --include-ai   # also keep companies that only
                                                # have fuzzy AI-native matches
"""

import csv, sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

BASE = Path(__file__).resolve().parent
SRC  = BASE / "registry_audit.csv"
OUT  = BASE / "active_companies.csv"


def main():
    if not SRC.exists():
        print("registry_audit.csv not found. Run:  python audit.py")
        return
    include_ai = "--include-ai" in sys.argv

    with open(SRC, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    keep = []
    for r in rows:
        product = int(r.get("india_product") or 0)
        maybe   = int(r.get("ai_native_maybe") or 0)
        if r.get("status") == "ok" and (product > 0 or (include_ai and maybe > 0)):
            keep.append(r)
    keep.sort(key=lambda r: (-int(r["india_product"]), -int(r["ai_native_maybe"])))

    fields = ["company_name", "ats", "identifier", "india", "india_product",
              "ai_native_maybe", "examples"]
    with open(OUT, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(keep)

    print(f"{len(keep)} of {len(rows)} companies have open India product roles.\n")
    for r in keep:
        print(f"{r['company_name'][:26]:<26} {r['ats']:<15} {r['india_product']:>3} roles | {r['examples'][:80]}")
    print(f"\nSaved -> {OUT.name}")


if __name__ == "__main__":
    main()
