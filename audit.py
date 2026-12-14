"""
Registry audit - which companies are actually worth scanning?

For every company in companies.csv it fetches ALL currently open jobs (not just
the last 3 days) and counts:
    india          open jobs located in India (any function)
    india_product  of those, how many pass the title rules in filter_jobs.py
                   (core / ai_native / adjacent - i.e. not rejected)

Writes registry_audit.csv and prints a summary.

Run:  python audit.py            # report only, changes nothing
      python audit.py --prune    # also drop companies with 0 India jobs
                                 # (old list saved as companies_backup.csv)
      python audit.py --limit 20 # quick test on the first 20 companies
      python audit.py --days 2   # count only product roles posted in last 2 days
"""

import csv, sys, time, shutil
import urllib.error
from datetime import datetime, timezone, timedelta
from pathlib import Path

from collect import ADAPTERS
from filter_jobs import classify_title

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

BASE     = Path(__file__).resolve().parent
REGISTRY = BASE / "companies.csv"
OUT      = BASE / "registry_audit.csv"
BACKUP   = BASE / "companies_backup.csv"


def main():
    limit = None
    if "--limit" in sys.argv:
        limit = int(sys.argv[sys.argv.index("--limit") + 1])
    prune = "--prune" in sys.argv
    days = None
    if "--days" in sys.argv:
        days = int(sys.argv[sys.argv.index("--days") + 1])
    cutoff = datetime.now(timezone.utc) - timedelta(days=days) if days else None

    with open(REGISTRY, newline="", encoding="utf-8") as f:
        companies = list(csv.DictReader(f))
    todo = companies[:limit] if limit else companies

    results = []
    for i, c in enumerate(todo, 1):
        name, ats, ident = c["company_name"].strip(), c["ats"].strip().lower(), c["identifier"].strip()
        status, india, product, maybe, examples = "ok", 0, 0, 0, []
        try:
            jobs = ADAPTERS[ats](name, ident)
            india = len(jobs)
            for j in jobs:
                # --days N: only count jobs posted within the last N days
                if cutoff and not (j["posted_at"] and j["posted_at"] > cutoff):
                    continue
                group, _ = classify_title(j["title"])
                if group in ("core", "product", "adjacent"):   # real product-type titles
                    product += 1
                    if len(examples) < 3:
                        examples.append(j["title"])
                elif group == "ai_native":              # fuzzy bucket: needs a human look
                    maybe += 1
        except urllib.error.HTTPError as e:
            status = f"HTTP {e.code}"
        except Exception as e:
            status = f"error: {type(e).__name__}"
        results.append(dict(company_name=name, ats=ats, identifier=ident, status=status,
                            india=india, india_product=product, ai_native_maybe=maybe,
                            examples=" | ".join(examples)))
        print(f"[{i:>3}/{len(todo)}] {name[:26]:<26} {ats:<15} india={india:<4} product={product:<3} {status if status != 'ok' else ''}")
        time.sleep(0.5)

    results.sort(key=lambda r: (-r["india_product"], -r["india"]))
    with open(OUT, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(results[0].keys()))
        w.writeheader()
        w.writerows(results)

    n = len(results)
    dead    = [r for r in results if r["status"] != "ok"]
    no_ind  = [r for r in results if r["status"] == "ok" and r["india"] == 0]
    ind_np  = [r for r in results if r["india"] > 0 and r["india_product"] == 0]
    good    = [r for r in results if r["india_product"] > 0]
    print("\n================ AUDIT ================")
    print(f"Companies checked                      : {n}")
    print(f"  India jobs AND open product roles    : {len(good)}   <- the useful core")
    print(f"  India jobs, no product role right now: {len(ind_np)}   <- keep, may open later")
    print(f"  No India jobs at all                 : {len(no_ind)}   <- wasted requests")
    print(f"  Dead / unreachable board             : {len(dead)}   <- wasted requests")
    print(f"Open India product-type roles in total : {sum(r['india_product'] for r in results)}")
    print(f"Full table -> {OUT.name}")

    print("\n====== COMPANIES WITH OPEN INDIA PRODUCT ROLES (best first) ======")
    for r in good:
        print(f"{r['company_name'][:24]:<24} {r['ats']:<15} {r['india_product']:>3} roles | {r['examples'][:90]}")

    if prune:
        if limit or days:
            print("\n--prune ignored with --limit/--days (would drop companies wrongly).")
            return
        drop = {(r["ats"], r["identifier"].lower()) for r in dead + no_ind}
        keep = [c for c in companies
                if (c["ats"].strip().lower(), c["identifier"].strip().lower()) not in drop]
        shutil.copyfile(REGISTRY, BACKUP)
        # remember who was dropped so find_boards.py never adds them back
        pruned_file = BASE / "pruned.csv"
        known = set()
        if pruned_file.exists():
            with open(pruned_file, newline="", encoding="utf-8") as f:
                known = {(r["ats"].strip().lower(), r["identifier"].strip().lower())
                         for r in csv.DictReader(f)}
        new_drops = [c for c in companies
                     if (c["ats"].strip().lower(), c["identifier"].strip().lower()) in drop
                     and (c["ats"].strip().lower(), c["identifier"].strip().lower()) not in known]
        write_header = not pruned_file.exists()
        with open(pruned_file, "a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=["company_name", "ats", "identifier"])
            if write_header:
                w.writeheader()
            w.writerows(new_drops)
        with open(REGISTRY, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=["company_name", "ats", "identifier"])
            w.writeheader()
            w.writerows(keep)
        print(f"\nPruned: {len(companies)} -> {len(keep)} companies. Old list saved as {BACKUP.name}.")
    else:
        print("\nNothing was changed. To drop the 'no India' and 'dead' ones:  python audit.py --prune")


if __name__ == "__main__":
    main()
