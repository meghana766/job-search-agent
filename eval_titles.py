"""Quick recall check: do your 6 applied roles survive the title filter?"""
from filter_jobs import classify_title

applied = [
    "GTM AI Ops",
    "AI Deployment Manager",
    "AI Deployment Lead",
    "Product Experience Specialist",
    "AI Ops Application Operations Lead",
    "Product Strategy & Automations Specialist",
]
print("recall check on your 6 applied roles:")
hit = 0
for t in applied:
    g, r = classify_title(t)
    ok = g != "reject"
    hit += ok
    print(f"  {'PASS' if ok else 'MISS':<4} [{g:<9}] {t}  ({r})")
print(f"\nrecall: {hit}/6")
