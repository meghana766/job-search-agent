"""Experience extraction, classification and enforcement.  Run:  python -m pytest -q"""
import csv
import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import experience as x  # noqa: E402

# Filler with no numbers, so a test text is long enough to count as a real description
PAD = (" About the team: we build tools that help people do their best work, and we care about "
       "clear writing, kind feedback and shipping things that matter to customers. You will work "
       "with design, engineering and operations partners across regions every week. We offer "
       "flexible working, learning budgets and a friendly, inclusive culture for everyone.")
assert len(PAD) >= x.MIN_DESC_CHARS


def A(text, title=""):
    return x.assess(text + PAD, title)


# ----------------------------------------------------------------------------- extraction
# (text, mandatory minimum, preferred minimum, status)
CASES = [
    # standard numerical formats
    ("5+ years of experience.", 5, None, "REJECTED"),
    ("5 or more years of experience", 5, None, "REJECTED"),
    ("5 years or more of experience in operations", 5, None, "REJECTED"),
    ("Minimum 5 years of experience", 5, None, "REJECTED"),
    ("Minimum of 5 years of experience", 5, None, "REJECTED"),
    ("A minimum of 5 years' experience in banking", 5, None, "REJECTED"),
    ("8 years experience", 8, None, "REJECTED"),
    ("Experience: 7+ yrs", 7, None, "REJECTED"),
    ("Experience - 5 to 8 Years", 5, None, "REJECTED"),
    ("Total experience atleast 8.6yrs and above", 8.6, None, "REJECTED"),
    ("2+ years", 2, None, "ELIGIBLE"),
    ("2 years of relevant experience", 2, None, "ELIGIBLE"),
    ("4 years of professional experience", 4, None, "ELIGIBLE"),
    ("3.5+ years of experience managing data at scale", 3.5, None, "ELIGIBLE"),
    # written-out numbers
    ("At least five years of experience", 5, None, "REJECTED"),
    ("You will have five years of hands-on product experience", 5, None, "REJECTED"),
    ("A minimum of five years' relevant experience is required", 5, None, "REJECTED"),
    ("A minimum of two (2) years of experience", 2, None, "ELIGIBLE"),
    ("three years of experience in customer success", 3, None, "ELIGIBLE"),
    # ranges
    ("5-7 years of experience", 5, None, "REJECTED"),
    ("5–7 years of experience", 5, None, "REJECTED"),
    ("4 to 6 years", 4, None, "ELIGIBLE"),
    ("3-5 years", 3, None, "ELIGIBLE"),
    ("0-2 years of experience", 0, None, "ELIGIBLE"),
    ("1-3 years of experience", 1, None, "ELIGIBLE"),
    ("2-3 years of experience", 2, None, "ELIGIBLE"),
    ("Between 3 and 5 years of experience", 3, None, "ELIGIBLE"),
    ("2-5 or more years of relevant job experience", 2, None, "ELIGIBLE"),
    ("2-4years of experience in application support", 2, None, "ELIGIBLE"),
    # months
    ("60 months of experience", 5, None, "REJECTED"),
    ("18 months of experience in a SaaS company", 1.5, None, "ELIGIBLE"),
    # domain-specific
    ("5 years in product management", 5, None, "REJECTED"),
    ("Minimum 5 years in financial services", 5, None, "REJECTED"),
    ("5 years of experience managing cross-functional teams", 5, None, "REJECTED"),
    ("3 years as a business analyst", 3, None, "ELIGIBLE"),
    # mandatory vs preferred
    ("Minimum 5 years of experience, preferably 7 years.", 5, 7, "REJECTED"),
    ("2+ years of experience preferred.", None, 2, "ELIGIBLE"),
    ("5 years of experience with Python preferred.", None, 5, "ELIGIBLE"),
    ("3 years of experience required, 5 years preferred.", 3, 5, "ELIGIBLE"),
    ("Preferred: 6+ years of experience in consulting", None, 6, "ELIGIBLE"),
    ("Ideally 5+ years in consulting. 2 years of experience required.", 2, 5, "ELIGIBLE"),
    ("An experience of 5-7 years in accounting would be an advantage", None, 5, "ELIGIBLE"),
    ("Experience of 8-12 years will be preferred", None, 8, "ELIGIBLE"),
    ("6+ years of experience in sales (preferred)", None, 6, "ELIGIBLE"),
    # "preferably" qualifies the add-on, not the years
    ("7-12 years in Strategic Planning or B2B sales preferably with some experience in Pharma industry", 7, None, "REJECTED"),
    # multiple / conflicting requirements: the highest required minimum decides
    ("3-5 years of experience. Minimum of 6 years in risk management.", 6, None, "REJECTED"),
    ("6+ years of PM experience, with at least 2 years in growth", 6, None, "REJECTED"),
    ("10+ years of overall experience including 5+ years of hands-on experience with Genesys", 10, None, "REJECTED"),
    ("Bachelor's + 7 years of related experience, or Master's + 6 years of related experience", 7, None, "REJECTED"),
    # maximum experience
    ("Up to 3 years of experience", None, None, "ELIGIBLE"),
    ("Not more than 4 years of experience", None, None, "ELIGIBLE"),
    # missing experience information
    ("We are hiring a product operations associate to run our launch process.", None, None, "ELIGIBLE"),
    # unrelated numbers that are not requirements
    ("For over 10 years, we have served clients. Must have 3+ years of experience.", 3, None, "ELIGIBLE"),
    ("We have been around for 25 years. 2 years of experience required.", 2, None, "ELIGIBLE"),
    ("Candidates must be below 30 years of age. 2 years of experience required.", 2, None, "ELIGIBLE"),
    ("This is a 2 year contract role. 1 year of experience required.", 1, None, "ELIGIBLE"),
    ("Grow the business 3x in the next 2 years.", None, None, "ELIGIBLE"),
    ("Restaurant owners do not operate on 9-to-5 schedules. 1-3 years of field sales experience", 1, None, "ELIGIBLE"),
    ("Celebrating 50 years of innovation. 2+ years of experience", 2, None, "ELIGIBLE"),
    ("Our 5-year plan is ambitious. 2 years of experience in operations", 2, None, "ELIGIBLE"),
    ("Valid for 2 years after joining. 3 years of experience required", 3, None, "ELIGIBLE"),
    # unusual sentence structures
    ("Candidates with over 5 years of experience in audit", 5, None, "REJECTED"),
    ("What we are looking for At least 5 years of growth marketing experience", 5, None, "REJECTED"),
    ("Should have a minimum experience of 5 years of working as Field Service engineer", 5, None, "REJECTED"),
    ("Total Experience required - 6 years", 6, None, "REJECTED"),
    ("10 year+ demonstrated hands-on experience with SCCM", 10, None, "REJECTED"),
]


@pytest.mark.parametrize("text,mand,pref,status", CASES, ids=[c[0][:48] for c in CASES])
def test_extraction(text, mand, pref, status):
    a = A(text)
    assert a["mandatory_min_years"] == mand
    assert a["preferred_min_years"] == pref
    assert a["experience_status"] == status


def test_at_least_50_cases():
    assert len(CASES) >= 50


# ----------------------------------------------------------------------------- eligibility table (your rules)
@pytest.mark.parametrize("text,status", [
    ("0-2 years of experience", "ELIGIBLE"),
    ("1-3 years of experience", "ELIGIBLE"),
    ("2-3 years of experience", "ELIGIBLE"),
    ("Minimum 3 years of experience", "ELIGIBLE"),
    ("Minimum 4 years of experience", "ELIGIBLE"),
    ("5+ years of experience", "REJECTED"),
    ("5-7 years of experience", "REJECTED"),
    ("3-5 years of experience", "ELIGIBLE"),
    ("We value curiosity.", "ELIGIBLE"),
    ("2 years of experience required. 5 years of experience preferred.", "ELIGIBLE"),
])
def test_eligibility_table(text, status):
    assert A(text)["experience_status"] == status


# ----------------------------------------------------------------------------- structure and evidence
def test_evidence_has_quote_value_type_and_location():
    a = A("Minimum 5 years in financial services, preferably 7 years.")
    ev = a["experience_evidence"]
    assert len(ev) == 2
    req = next(r for r in ev if r["requirement"] == "mandatory")
    assert req["min_years"] == 5 and req["scope"] == "domain" and req["domain"] == "financial services"
    assert req["source"] == "description"
    norm = x.normalise("Minimum 5 years in financial services, preferably 7 years." + PAD)
    assert norm[req["start"]:req["end"]] == req["match"]          # location points at the real words
    assert req["quote"] in norm                                     # quote is from the posting, not invented
    assert a["domain_specific_experience"][0]["domain"] == "financial services"


def test_no_fabricated_evidence_when_nothing_stated():
    a = A("A great place to work.")
    assert a["experience_evidence"] == [] and a["mandatory_min_years"] is None


def test_unknown_when_no_description():
    a = x.assess("", "Business Operations Manager")
    assert a["experience_status"] == "UNKNOWN" and a["confidence"] < 0.5


def test_title_years_count_when_description_missing():
    assert x.assess("", "Finance Systems Manager (8-12 years)")["experience_status"] == "REJECTED"
    assert x.assess("", "Senior Engineer - Product Owner - 8 Yrs to 12 Yrs")["experience_status"] == "REJECTED"
    assert x.assess("", "Engineering Program Manager (7+ Years)")["mandatory_min_years"] == 7
    assert x.assess("", "Business Analyst (2 to 4 Years)")["experience_status"] == "ELIGIBLE"


def test_ignored_mentions_are_recorded():
    a = A("For over 25 years we have led the market. 2 years of experience required.")
    assert any("history" in i["why"] or "too large" in i["why"] for i in a["ignored_mentions"])


# ----------------------------------------------------------------------------- HTML and ATS formats
def test_html_description():
    html = "<ul><li>Minimum&nbsp;5&nbsp;years of experience</li><li>SQL</li></ul><p>Nice team</p>"
    assert A(html)["experience_status"] == "REJECTED"


def test_html_preferred_section():
    html = ("<h3>Minimum Qualifications</h3><ul><li>3 years of experience in product</li></ul>"
            "<h3>Preferred Qualifications</h3><ul><li>6+ years of experience in networking</li></ul>")
    a = A(html)
    assert a["mandatory_min_years"] == 3 and a["preferred_min_years"] == 6 and a["experience_status"] == "ELIGIBLE"


def test_flattened_headings_like_workday():
    # stored descriptions are flattened to one line with headings inline
    t = ("Minimum Qualifications Bachelors + 3 years of related experience. "
         "Preferred Qualifications Ability to mentor others. 6+ years of experience in networking.")
    a = A(t)
    assert a["mandatory_min_years"] == 3 and a["preferred_min_years"] == 6


def test_smartrecruiters_glued_sentences():
    t = "**Job Description**Lead day-to-day operations.Graduate in any related field.10+ years of experience in RCM"
    assert A(t)["mandatory_min_years"] == 10


def test_glued_word_and_number():
    assert A("from concept to production10+ years with architecture experience")["mandatory_min_years"] == 10


def test_bullets_are_clause_breaks():
    t = "Requirements • 5+ years of experience in sales • MBA preferred"
    a = A(t)
    assert a["mandatory_min_years"] == 5


# ----------------------------------------------------------------------------- regression tests (bugs found in the audit)
def test_regression_number_words_were_missed():          # HSBC: "a minimum of five years' relevant experience"
    assert A("A minimum of five years' relevant experience is required")["mandatory_min_years"] == 5


def test_regression_or_more_was_missed():
    assert A("8 or More Years of Relevant Experience")["mandatory_min_years"] == 8


def test_regression_decimal_read_as_whole():             # old parser read "3.5+" as 5
    assert A("3.5+ years of experience")["mandatory_min_years"] == 3.5


def test_regression_preferred_counted_as_required():     # old parser rejected on preferred figures
    assert A("5 years of experience with Python preferred.")["experience_status"] == "ELIGIBLE"


def test_regression_schedule_not_experience():           # "9-to-5 schedules" was read as 5 years
    assert A("owners do not operate on 9-to-5 schedules")["mandatory_min_years"] is None


def test_regression_growth_marketing_not_history():      # "years of growth ..." was taken as company history
    assert A("At least 5 years of growth marketing experience")["mandatory_min_years"] == 5


def test_regression_inline_good_to_have_is_not_a_section():
    t = "Experience with: Docker, Kubernetes (Good to Have), FastAPI. B.E/B.Tech in CS 5+ years"
    assert A(t)["mandatory_min_years"] == 5


def test_regression_skills_heading_does_not_make_years_optional():
    t = "Mandatory Skills: PMO. Good to have skills: PMP certification. B.E, MBA, MTech 10 -15 Years"
    assert A(t)["mandatory_min_years"] == 10


def test_regression_next_heading_does_not_flip_requirement():
    t = "5+ years of applicable sales experience Preferred Qualifications Experience with Salesforce"
    assert A(t)["mandatory_min_years"] == 5


def test_regression_company_age_in_just_over():         # Sleek: "In just over 5 years, we have grown ..."
    a = A("In just over 5 years, we have grown to 500 people. Requirements 4 to 6 years of experience building products")
    assert a["mandatory_min_years"] == 4 and a["experience_status"] == "ELIGIBLE"


def test_regression_range_with_or_more():
    assert A("2-5 or more years of relevant job experience in technical support")["mandatory_min_years"] == 2


# ----------------------------------------------------------------------------- enforcement in the filter
def _jobs_db(path, rows):
    con = sqlite3.connect(path)
    con.execute("""CREATE TABLE jobs (uid TEXT PRIMARY KEY, company TEXT, ats TEXT, source_id TEXT, job_id TEXT,
        title TEXT, location_raw TEXT, city TEXT, remote_india INT, posted_at TEXT, url TEXT, description TEXT,
        first_seen TEXT)""")
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).isoformat()
    for uid, title, desc in rows:
        con.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (uid, "Acme", "greenhouse", "acme", uid, title, "Bengaluru, India", "Bengaluru", 0,
                     now, f"https://example.com/{uid}", desc, now))
    con.commit()
    con.close()


ROWS = [
    ("j1", "AI Operations Manager", "Minimum 6 years of experience in operations." + PAD),
    ("j2", "AI Operations Manager", "2-4 years of experience in operations. 7+ years preferred." + PAD),
    ("j3", "AI Operations Manager", ""),                                         # no description
    ("j4", "AI Operations Manager (8-12 years)", ""),                            # years only in the title
]


def test_filter_rejects_and_records(tmp_path, monkeypatch):
    import filter_jobs as f
    db = tmp_path / "jobs.db"
    _jobs_db(db, ROWS)
    monkeypatch.setattr(f, "DB", db)
    monkeypatch.setattr(f, "EXPORT", tmp_path / "shortlist.csv")
    monkeypatch.setattr(f, "DECISIONS", tmp_path / "decisions.jsonl")
    monkeypatch.setattr(sys, "argv", ["filter_jobs.py"])
    f.main()
    kept = {r["url"].rsplit("/", 1)[-1]: r for r in csv.DictReader(open(tmp_path / "shortlist.csv", encoding="utf-8"))}
    assert set(kept) == {"j2", "j3"}
    assert kept["j3"]["exp_status"] == "UNKNOWN" and kept["j2"]["exp_status"] == "ELIGIBLE"
    con = sqlite3.connect(db)
    st = dict(con.execute("SELECT uid, status FROM experience"))
    assert st == {"j1": "REJECTED", "j2": "ELIGIBLE", "j3": "UNKNOWN", "j4": "REJECTED"}
    stored = json.loads(con.execute("SELECT assessment FROM experience WHERE uid='j1'").fetchone()[0])
    assert stored["experience_evidence"][0]["quote"].startswith("Minimum 6 years")
    log = [json.loads(line) for line in open(tmp_path / "decisions.jsonl", encoding="utf-8")]
    assert {r["uid"]: r["outcome"] for r in log}["j1"] == "rejected: experience"


# ----------------------------------------------------------------------------- enforcement in the agent
@pytest.fixture
def agent_env(tmp_path, monkeypatch):
    import agent
    db = tmp_path / "jobs.db"
    _jobs_db(db, ROWS)
    monkeypatch.setattr(agent, "AGENT_DB", tmp_path / "agent.db")
    return agent, db


def test_agent_queue_leaves_out_rejected(agent_env):
    agent, db = agent_env
    jobs = sqlite3.connect(db)
    jobs.row_factory = sqlite3.Row
    queue = agent.candidates(jobs, agent.open_db())
    uids = [j["uid"] for j in queue]
    assert "j1" not in uids and "j4" not in uids
    assert uids.index("j2") < uids.index("j3")            # unverified (no description) goes last


def _verdict(**kw):
    v = {"verdict": "apply", "score": 90, "min_years": None, "years_quote": "", "skip_reason": "", "mba": "none",
         "recruiter": False, "ai_related": True, "reason": "Strong match for AI operations work.", "concern": "",
         "pay": "unclear", "pay_reason": ""}
    v.update(kw)
    return v


def test_model_cannot_override_required_years(agent_env):
    agent, _ = agent_env
    text = "Minimum 6 years of experience in operations." + PAD
    job = {"title": "AI Operations Manager", "_text": text, "url": "u"}
    v, err = agent.check_verdict(_verdict(), job)            # first: the model is shown the line and asked again
    assert v is None and "6" in err
    v, err = agent.check_verdict(_verdict(), job)            # it insists on "apply": the rules still win
    assert err is None and v["verdict"] == "skip" and v["exp_status"] == "REJECTED"


def test_model_years_quote_rejects(agent_env):
    agent, _ = agent_env
    text = "You should bring 5+ years of experience in consulting." + PAD
    job = {"title": "AI Solutions Consultant", "_text": text, "url": "u"}
    v, err = agent.check_verdict(_verdict(min_years=5, years_quote="5+ years of experience in consulting"), job)
    assert err is None and v["verdict"] == "skip"


def test_preferred_years_do_not_make_agent_skip(agent_env):
    agent, _ = agent_env
    text = "2 years of experience required. 6+ years of experience preferred." + PAD
    job = {"title": "AI Operations Manager", "_text": text, "url": "u"}
    v, err = agent.check_verdict(_verdict(min_years=2, years_quote="2 years of experience required"), job)
    assert err is None and v["verdict"] == "apply" and v["exp_status"] == "ELIGIBLE"


def test_report_never_lists_rejected_as_apply(agent_env):
    agent, _ = agent_env
    r = {"verdict": "apply", "title": "AI Operations Manager", "min_years": 6, "exp_status": None}
    assert agent.section(r) == "skip"
    r = {"verdict": "maybe", "title": "AI Operations Manager", "min_years": None, "exp_status": "REJECTED"}
    assert agent.section(r) == "skip"
    r = {"verdict": "apply", "title": "AI Operations Manager", "min_years": 4, "exp_status": "ELIGIBLE"}
    assert agent.section(r) == "apply"
