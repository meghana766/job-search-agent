"""
AI step - judges each shortlisted job against your brief with an LLM (Groq).

Reads shortlist.csv, pulls each job's full description from jobs.db, asks the
model for: fit (yes/maybe/no), the real minimum years of experience, and a one
line reason. Writes judged_shortlist.csv and prints it, best fits first.

The API key is read from the environment ONLY (never stored in any file):
    setx GROQ_API_KEY "your-key"        (then reopen the terminal)

Optional:  GROQ_MODEL  to change the model (default below).

Run:  python judge_jobs.py
Judge one bucket only:  python judge_jobs.py --group core
"""

import csv, html, json, os, re, sqlite3, sys, time, urllib.request, urllib.error
from pathlib import Path
from urllib.parse import urlparse

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

BASE   = Path(__file__).resolve().parent
DB     = BASE / "jobs.db"
SRC    = BASE / "shortlist.csv"
OUT    = BASE / "judged_shortlist.csv"

API_URL = "https://api.groq.com/openai/v1/chat/completions"
MODEL   = os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b")
MAX_DESC_CHARS = 9000   # start + end are kept if longer
SLEEP   = 2.5          # seconds between calls (free-tier friendly)

BRIEF = """You are screening job postings for a product manager in India.
Candidate: about 2.5 years of product management experience. Wants product
roles (Product Manager, Product Owner, Associate PM, technical/AI product
roles, product ops) and is also open to AI-native or product-adjacent roles
(product analyst, program manager, business analyst on a product team,
AI deployment / solutions roles) because her aim is to move toward AI product
work. Location: Mumbai/Bengaluru preferred, also Hyderabad/Gurugram/Noida/Pune.

"fit" is about WHAT THE ROLE IS only. Do NOT let years of experience change
the fit verdict - years are reported separately and handled elsewhere.
  "yes"   - clearly a product role (PM / PO / APM / product ops / technical
            product).
  "maybe" - product-adjacent or AI-native role worth a human look, or you
            genuinely cannot tell.
  "no"    - ONLY when clearly not product-related (pure engineering, sales,
            marketing, support, finance, pure back-office ops) or a
            director/VP-level role.
Do not answer "no" just because the title is not "Product Manager".

Experience - read the WHOLE description and report two numbers:
  "total_years": total years of professional experience the posting asks for
                 (e.g. "10+ years of experience" -> 10). null if not stated.
  "role_years":  years asked specifically in product management / the role's
                 own field (e.g. "3+ years of product management" -> 3,
                 "5 to 6 years of product management" -> 5). null if not stated.
If a sentence gives both (e.g. "10+ years of experience in which 3+ years of
product management") fill BOTH fields (10 and 3). For a range use the lower
number. Never guess or infer years from the title; use null if absent.

Reason: one short sentence (max 25 words) that points to something actually
in the posting, and mention the years requirement if there is one. Do not
speculate ("likely", "may").

Return ONLY JSON with these keys: "fit", "total_years", "role_years", "reason".
"""


def exp_label(total, role):
    """Decide the experience flag in code (not by the model).

    ok       - asks for 3 years or fewer, or nothing stated
    stretch  - asks for 4-6 years (a reach, but people do apply)
    far      - asks for 7+ years
    """
    nums = [n for n in (total, role) if isinstance(n, (int, float))]
    if not nums:
        return "unstated"
    need = max(nums)
    if need <= 3:
        return "ok"
    if need <= 6:
        return "stretch"
    return "far"


def _get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "job-search-agent/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def _plain(t):
    t = html.unescape(t or "")
    t = re.sub(r"<[^>]+>", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def fetch_full(url, fallback):
    """Fetch the complete job description straight from the company's board.

    The collector stores short/empty text for some boards (SmartRecruiters has
    none, Lever only the intro, Greenhouse is cut at 6000 chars). This pulls the
    full text for the one job. Falls back to what's in jobs.db on any failure.
    """
    try:
        parts = [p for p in urlparse(url).path.split("/") if p]
        host = urlparse(url).netloc.lower()
        if "smartrecruiters" in host and len(parts) >= 2:
            ident, jid = parts[0], parts[1]
            d = _get_json(f"https://api.smartrecruiters.com/v1/companies/{ident}/postings/{jid}")
            secs = (d.get("jobAd") or {}).get("sections") or {}
            text = " ".join(_plain((secs.get(k) or {}).get("text"))
                            for k in ("jobDescription", "qualifications",
                                      "additionalInformation", "companyDescription"))
        elif "greenhouse" in host and len(parts) >= 3:
            ident, jid = parts[0], parts[2]
            d = _get_json(f"https://boards-api.greenhouse.io/v1/boards/{ident}/jobs/{jid}")
            text = _plain(d.get("content"))
        elif "lever.co" in host and len(parts) >= 2:
            ident, jid = parts[0], parts[1]
            d = _get_json(f"https://api.lever.co/v0/postings/{ident}/{jid}")
            bits = [d.get("descriptionPlain", "")]
            for lst in d.get("lists") or []:
                bits.append(lst.get("text", ""))
                bits.append(_plain(lst.get("content")))
            bits.append(d.get("additionalPlain", ""))
            text = " ".join(b for b in bits if b)
        else:
            text = ""
    except Exception:
        text = ""
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) > len(fallback or "") else (fallback or "")


def trim(text):
    """Keep the start and the END of long text - years usually sit near the end."""
    if len(text) <= MAX_DESC_CHARS:
        return text
    half = MAX_DESC_CHARS // 2
    return text[:half] + " ... " + text[-half:]


def ask(api_key, title, company, location, description):
    body = {
        "model": MODEL,
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": BRIEF},
            {"role": "user", "content":
                f"Company: {company}\nTitle: {title}\nLocation: {location}\n\n"
                f"Description:\n{trim(description)}"},
        ],
    }
    req = urllib.request.Request(
        API_URL, data=json.dumps(body).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}",
                 "Content-Type": "application/json",
                 "User-Agent": "job-search-agent/1.0"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                data = json.load(r)
            return json.loads(data["choices"][0]["message"]["content"])
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 2:      # rate limited: wait, retry
                time.sleep(15 * (attempt + 1))
                continue
            raise
    return None


def list_models(api_key):
    req = urllib.request.Request(
        "https://api.groq.com/openai/v1/models",
        headers={"Authorization": f"Bearer {api_key}",
                 "User-Agent": "job-search-agent/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.load(r)
    ids = sorted(m["id"] for m in data.get("data", []))
    print("Models your key can use:")
    for m in ids:
        print("  ", m)


def main():
    api_key = os.environ.get("GROQ_API_KEY", "").strip()
    if not api_key:
        print("GROQ_API_KEY is not set.\n"
              "Set it once (then reopen the terminal):\n"
              '    setx GROQ_API_KEY "your-key"')
        return
    if "--models" in sys.argv:
        list_models(api_key)
        return
    # optional: judge only one bucket, e.g. --group core
    group_filter = None
    if "--group" in sys.argv:
        group_filter = sys.argv[sys.argv.index("--group") + 1].lower()
    if not SRC.exists():
        print("shortlist.csv not found. Run:  python filter_jobs.py")
        return

    with open(SRC, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        print("shortlist.csv is empty - nothing to judge.")
        return
    if group_filter:
        rows = [r for r in rows if r.get("group", "").lower() == group_filter]
        if not rows:
            print(f"No rows in group '{group_filter}' - nothing to judge.")
            return

    con = sqlite3.connect(DB)
    desc_by_url = {u: d for u, d in con.execute("SELECT url, description FROM jobs")}
    con.close()

    print(f"Judging {len(rows)} job(s) with {MODEL}...\n")
    out = []
    for i, r in enumerate(rows, 1):
        desc = fetch_full(r["url"], desc_by_url.get(r["url"], "") or "")
        if not desc:
            print(f"      (no description found for {r['company']} - judging from title only)")
        try:
            v = ask(api_key, r["title"], r["company"], r["location"], desc) or {}
            fit    = str(v.get("fit", "?")).lower()
            total  = v.get("total_years")
            role   = v.get("role_years")
            reason = str(v.get("reason", "")).strip()
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                print(f"Auth failed (HTTP {e.code}). Check GROQ_API_KEY.")
                return
            try:
                detail = json.loads(e.read().decode("utf-8")).get("error", {}).get("message", "")
            except Exception:
                detail = ""
            if e.code == 404 and i == 1:
                print(f"Groq returned 404: {detail}\n"
                      f"Model used: {MODEL}\n"
                      "List the models your key can use:  python judge_jobs.py --models\n"
                      'Then set one:  setx GROQ_MODEL "model-id"  (reopen terminal)')
                return
            fit, total, role, reason = "?", None, None, f"API error HTTP {e.code} {detail}"[:120]
        except Exception as e:
            fit, total, role, reason = "?", None, None, f"error: {type(e).__name__}"
        out.append({**r, "ai_fit": fit,
                    "ai_total_years": "" if total is None else total,
                    "ai_role_years": "" if role is None else role,
                    "ai_exp": exp_label(total, role),
                    "ai_reason": reason})
        print(f"[{i:>2}/{len(rows)}] {fit:<5} {r['company'][:22]:<22} {r['title'][:44]}")
        time.sleep(SLEEP)

    order = {"yes": 0, "maybe": 1, "?": 2, "no": 3}
    exp_order = {"ok": 0, "unstated": 0, "stretch": 1, "far": 2}
    out.sort(key=lambda x: (order.get(x["ai_fit"], 2), exp_order.get(x["ai_exp"], 0)))

    fields = list(rows[0].keys()) + ["ai_fit", "ai_total_years", "ai_role_years",
                                     "ai_exp", "ai_reason"]
    with open(OUT, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(out)

    print("\n====== AI VERDICTS (best first) ======")
    for x in out:
        tot = x["ai_total_years"] if x["ai_total_years"] != "" else "-"
        rol = x["ai_role_years"] if x["ai_role_years"] != "" else "-"
        print(f"{x['ai_fit']:<5} {x['company'][:20]:<20} {x['title'][:38]:<38} "
              f"| total {tot}y, role {rol}y [{x['ai_exp']}] | {x['ai_reason']}")
    print(f"\nSaved -> {OUT.name}")


if __name__ == "__main__":
    main()
