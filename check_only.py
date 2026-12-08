"""Check the boards already found (skips reading the Common Crawl index) and
write new_boards_review.csv. Resumes from find_boards_cache.json."""
import sys
sys.dont_write_bytecode = True
import find_boards as fb
from collections import Counter
from boards import load_registry

cache = fb.load_cache()
rows, seen = load_registry()
fb.check_all(cache, seen)
out = fb.write_review(cache, seen, rows)
print("With India jobs:", dict(Counter(o["ats"] for o in out)))
print("Decision:", dict(Counter(o["decision"] for o in out)))
print("Written to", fb.REVIEW.name)
