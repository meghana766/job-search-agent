"""Workday collection: which descriptions are fetched, the run split, fail logging."""
import sys, urllib.error
from datetime import datetime
from email.message import Message
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import collect
from filter_jobs import worth_reading


def test_worth_reading_title_passes():
    assert worth_reading("Technical Program Manager, AI Platform")
    assert worth_reading("AI Operations Manager")


def test_worth_reading_generic_title_the_jd_may_rescue():
    assert worth_reading("Technical Specialist")


def test_worth_reading_skips_titles_the_jd_cannot_change():
    assert not worth_reading("Senior Software Engineer")
    assert not worth_reading("Director, Product Management")
    assert not worth_reading("Payroll Analyst")
    assert not worth_reading("Account Executive")


def test_split_weekdays_by_morning_and_afternoon(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["collect.py"])
    assert collect.workday_plan(datetime(2026, 12, 23, 7, 30)) == 0      # Wednesday
    assert collect.workday_plan(datetime(2026, 12, 23, 15, 30)) == 1


def test_weekend_runs_take_every_board(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["collect.py"])
    assert collect.workday_plan(datetime(2026, 12, 26, 15, 30)) is None   # Saturday
    assert collect.workday_plan(datetime(2026, 12, 27, 18, 0)) is None    # Sunday


def test_all_workday_flag(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["collect.py", "--all-workday"])
    assert collect.workday_plan(datetime(2026, 12, 23, 7, 30)) is None


def test_halves_are_stable_and_both_used():
    ids = [f"tenant{i}.wd5/Site" for i in range(200)]
    halves = [collect.workday_half(i) for i in ids]
    assert halves == [collect.workday_half(i) for i in ids]
    assert 60 < sum(halves) < 140


def test_fail_details_names_the_challenge():
    h = Message()
    h["Server"] = "cloudflare"
    h["Cf-Mitigated"] = "challenge"
    h["Cf-Ray"] = "abc-EWR"
    e = urllib.error.HTTPError("https://x.wd1.myworkdayjobs.com/wday/cxs/x/S/jobs", 429, "Too Many", h, None)
    s = collect.fail_details(e)
    assert "url=https://x.wd1.myworkdayjobs.com/wday/cxs/x/S/jobs" in s
    assert "cf-mitigated=challenge" in s and "retry-after=-" in s and "cf-ray=abc-EWR" in s
    assert "at=20" in s
