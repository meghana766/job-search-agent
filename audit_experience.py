"""Audit of experience decisions on every stored job - old rules vs experience.py.

Reads jobs.db and agent.db; changes no job or verdict. It only adds each job's new
assessment to jobs.db (table experience). Writes:
  experience_audit.csv   one row per job whose decision changed or that needs a look
  experience_audit.md    summary: counts, examples, ambiguous cases

Run:  python audit_experience.py            (all stored jobs)
      python audit_experience.py --days 7   (only jobs posted in the last 7 days)
"""
import csv
import json
import re
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import experience
from filter_jobs import BLOCKLIST, classify_job, loc_tier, save_assessments, is_senior

BASE = Path(__file__).resolve().parent
OUT_CSV = BASE / "experience_audit.csv"
OUT_MD = BASE / "experience_audit.md"

# ----- the rules as they were before experience.py (filter_jobs.py at b4bf4d2), for comparison
_OLD = [
    re.compile(r'(\d{1,2})\s*(?:years?|yrs?)?\s*(?:\+|plus)?\s*(?:-|to|–|—)\s*(\d{1,2})\s*\+?\s*(?:years?|yrs?)\b', re.I),
    re.compile(r'(?:minimum|min\.?|at[-\s]least|>=|over)\s*(\d{1,2})\s*\+?\s*years?', re.I),
    re.compile(r'(\d{1,2})\s*\+\s*years?', re.I),
    re.compile(r'(\d{1,2})\s*years?\s+(?:of\s+)?(?:relevant\s+|total\s+|professional\s+)?experience', re.I),
]
_OLD_HB = re.compile(r'(for\s+over|more\s+than|over\s+the\s+(?:past|last)|founded|history|since|legacy|been\s+around)[^.]{0,40}$', re.I)
_OLD_HA = re.compile(r'^[^.]{0,40}(of\s+(?:history|innovation|serving|trust|excellence)|in\s+business|old\b)', re.I)


def old_parse(text):
    if not text:
        return None
    found, ranges = [], []
    for m in _OLD[0].finditer(text):
        ranges.append((m.start(), m.end()))
        found.append((m.start(), m.end(), int(m.group(1))))
    for pat in _OLD[1:]:
        for m in pat.finditer(text):
            if any(s <= m.start() < e for s, e in ranges):
                continue
            found.append((m.start(), m.end(), int(m.group(1))))
    best = None
    for s, e, n in found:
        if not 0 < n <= 15 or _OLD_HB.search(text[max(0, s - 60):e]) or _OLD_HA.search(text[e:e + 60]):
            continue
        best = n if best is None else max(best, n)
    return best


def old_decision(desc, title):
    ys = [y for y in (old_parse(desc), old_parse(title)) if y is not None]
    y = max(ys) if ys else None
    if y is None:
        return "pass", "exp unstated"
    limit = 4 if is_senior(title) else 5             # the old senior-title rule
    return ("reject" if y >= limit else "pass"), f"{y}y" + (" (senior title)" if is_senior(title) else "")


def main():
    days = float(sys.argv[sys.argv.index("--days") + 1]) if "--days" in sys.argv else None
    jdb = sqlite3.connect(BASE / "jobs.db")
    jdb.row_factory = sqlite3.Row
    q, args = "SELECT * FROM jobs", ()
    if days:
        q, args = q + " WHERE posted_at > ?", ((datetime.now(timezone.utc) - timedelta(days=days)).isoformat(),)
    rows = jdb.execute(q, args).fetchall()

    assessments, out, stats = [], [], Counter()
    ambiguous = []
    by_uid = {}
    for r in rows:
        a = experience.assess(r["description"], r["title"])
        by_uid[r["uid"]] = (r, a)
        assessments.append((r["uid"], a, {"company": r["company"], "title": r["title"], "url": r["url"],
                                          "ats": r["ats"], "outcome": "audit"}))
        qualified = ((r["source_id"] or "").lower() not in BLOCKLIST
                     and classify_job(r["title"], r["description"])[0] != "reject"
                     and loc_tier(r["city"], r["remote_india"], r["location_raw"])[0] != "reject")
        old_v, old_label = old_decision(r["description"], r["title"])
        new_v = "reject" if a["experience_status"] == "REJECTED" else "pass"
        stats["jobs"] += 1
        stats["status " + a["experience_status"]] += 1
        if not qualified:
            continue
        stats["title+location qualified"] += 1
        stats[f"qualified, {a['experience_status']}"] += 1
        if a["experience_status"] == "UNKNOWN":
            stats[f"no description ({r['ats']})"] += 1
        change = None
        if old_v == "pass" and new_v == "reject":
            change, stats["wrongly included before (now rejected)"] = "was wrongly included", stats["wrongly included before (now rejected)"] + 1
        elif old_v == "reject" and new_v == "pass":
            change, stats["wrongly excluded before (now eligible)"] = "was wrongly excluded", stats["wrongly excluded before (now eligible)"] + 1
        decider = next((e for e in a["experience_evidence"]
                        if e["requirement"] == "mandatory" and e["min_years"] == a["mandatory_min_years"]), None)
        if a["experience_status"] != "UNKNOWN" and (
                (decider and decider["confidence"] < 0.8 and abs((a["mandatory_min_years"] or 0) - experience.REJECT_AT_YEARS) <= 1)
                or (a["mandatory_min_years"] is None and (a["preferred_min_years"] or 0) >= experience.REJECT_AT_YEARS)):
            ambiguous.append((r, a))
        if change or a["experience_status"] == "UNKNOWN":
            out.append({
                "change": change or "description missing - not verified",
                "title": r["title"], "company": r["company"], "url": r["url"], "ats": r["ats"],
                "posted": (r["posted_at"] or "")[:10],
                "old": f"{old_v} ({old_label})", "new": f"{a['experience_status']} ({experience.label(a)})",
                "evidence": decider["quote"] if decider else "; ".join(e["quote"] for e in a["experience_evidence"])[:300],
                "reason": a["reason"],
            })

    save_assessments(jdb, assessments)        # adds / refreshes the experience table only
    import filter_jobs
    jdb.close()

    # verdicts the agent already gave: kept as they are; listed when the rules now reject them
    vout = []
    vdb = sqlite3.connect(BASE / "agent.db")
    vdb.row_factory = sqlite3.Row
    for v in vdb.execute("SELECT * FROM verdicts"):
        if v["uid"] not in by_uid:
            continue
        r, a = by_uid[v["uid"]]
        model_rej = v["min_years"] is not None and v["min_years"] >= experience.REJECT_AT_YEARS
        stats["verdicts checked"] += 1
        if v["verdict"] != "skip" and (a["experience_status"] == "REJECTED" or model_rej):
            stats["verdicts apply/maybe/pay/mba that ask 5+ required"] += 1
            vout.append({"change": f"agent said {v['verdict']} - now skip on experience (report hides it from apply/maybe)",
                         "title": v["title"], "company": v["company"], "url": v["url"], "ats": r["ats"],
                         "posted": (v["posted_at"] or "")[:10],
                         "old": f"{v['verdict']} (model: {v['min_years']} years)",
                         "new": f"{a['experience_status']} ({experience.label(a)})",
                         "evidence": (a["experience_evidence"][0]["quote"] if a["experience_evidence"] else v["years_note"] or ""),
                         "reason": a["reason"]})
        if v["verdict"] == "skip" and v["concern"] and "years" in (v["concern"] or "") and a["experience_status"] == "ELIGIBLE":
            stats["verdicts skipped on years that the rules now find eligible"] += 1
            vout.append({"change": "agent skipped on years - rules now eligible (look again)",
                         "title": v["title"], "company": v["company"], "url": v["url"], "ats": r["ats"],
                         "posted": (v["posted_at"] or "")[:10], "old": f"skip ({v['concern'][:80]})",
                         "new": f"{a['experience_status']} ({experience.label(a)})",
                         "evidence": "; ".join(e["quote"] for e in a["experience_evidence"])[:300], "reason": a["reason"]})

    fields = ["change", "title", "company", "url", "ats", "posted", "old", "new", "evidence", "reason"]
    with open(OUT_CSV, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for row in sorted(vout, key=lambda x: x["change"]) + sorted(out, key=lambda x: (x["change"], x["posted"]), reverse=False):
            w.writerow(row)

    lines = [f"# Experience audit - {datetime.now().strftime('%d %b %Y %H:%M')}", "",
             f"Scope: {'last %g days' % days if days else 'all stored jobs'}. Old rules = filter_jobs.py before "
             "experience.py; new rules = experience.py. No job or verdict was changed.", "", "## Counts", ""]
    lines += [f"- {k}: {v}" for k, v in sorted(stats.items())]
    for title, kind in (("Wrongly included before (now rejected)", "was wrongly included"),
                        ("Wrongly excluded before (now eligible)", "was wrongly excluded")):
        ex = [o for o in out if o["change"] == kind][:15]
        lines += ["", f"## {title} - examples", ""]
        lines += [f"- **{o['company']} - {o['title']}** | old {o['old']} -> new {o['new']} | \"{o['evidence'][:140]}\""
                  for o in ex]
    lines += ["", "## Agent verdicts affected", ""]
    lines += [f"- **{o['company']} - {o['title']}** | {o['old']} -> {o['new']} | {o['change']}" for o in vout] or ["- none"]
    lines += ["", f"## Ambiguous cases ({len(ambiguous)}) - check these by hand", ""]
    for r, a in ambiguous[:25]:
        ev = "; ".join(f"{e['requirement']} {e['min_years']}: \"{e['quote'][:90]}\"" for e in a["experience_evidence"][:3])
        lines.append(f"- **{r['company']} - {r['title']}** | {a['experience_status']} | {ev}")
    OUT_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines[:40]))
    print(f"\nWrote {OUT_CSV.name} ({len(out) + len(vout)} rows) and {OUT_MD.name}")


if __name__ == "__main__":
    main()
