"""Title rules for consultant roles (added 24 Dec 2026)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from filter_jobs import classify_title, consultant_kind

KEEP = [
    ("Technical Consultant", "technical"),
    ("Senior Technical Consultant", "technical"),
    ("Implementation Consultant", "technical"),
    ("Solution Consultant", "technical"),
    ("AI Consultant", "ai"),
    ("GenAI Lead Consultant", "ai"),
    ("Salesforce Consultant, Revenue Cloud", "platform"),
    ("SAP SD and TM Functional consultant", "platform"),
    ("ServiceNow Technical Consultant", "platform"),
    ("D365 F&O Technical Consultant", "platform"),
    ("Power BI Consultant (Power Apps and Automate)", "platform"),
]
REJECT = ["Consultant", "Lead Consultant", "Sales Consultant", "Tax Consultant",
          "Cyber Security Consultant", "Software Engineer Consultant",
          "(English C1, remote) Technical Support Consultant, Networking", "Director, Technical Consulting",
          "Principal AI Architect / AI Practice Lead -  Tieto Tech Consulting (m/f/d)"]


@pytest.mark.parametrize("title,kind", KEEP)
def test_wanted_consultants_are_kept(title, kind):
    assert consultant_kind(title) == kind
    assert classify_title(title)[0] == "core"


@pytest.mark.parametrize("title", REJECT)
def test_other_consultant_titles_stay_out(title):
    assert classify_title(title)[0] == "reject"


FINTECH_KEEP = ["Strategy & Operations Manager - Lending", "Credit Transformation Manager",
                "Lending Transformation Lead", "Business Operations Manager, Loans"]
FINTECH_REJECT = ["Credit Analyst", "Underwriter", "Loan Processing Executive",
                  "Credit Strategy Manager - Card Portfolio Risk Strategy"]


@pytest.mark.parametrize("title", FINTECH_KEEP)
def test_fintech_strategy_titles_are_kept(title):
    assert classify_title(title)[0] == "core"


@pytest.mark.parametrize("title", FINTECH_REJECT)
def test_back_office_fintech_titles_stay_out(title):
    assert classify_title(title)[0] != "core"


@pytest.mark.parametrize("title", ["AI Quality Analyst", "AI Evaluation Specialist",
                                   "Conversational AI Operations Manager", "AI Governance Analyst"])
def test_ai_quality_titles_are_kept(title):
    assert classify_title(title)[0] == "core"


FAMILY_CORE = ["Business Process Re-engineering Analyst", "Transformation Office Analyst",
               "Enterprise Applications Analyst", "API Integration Analyst", "PMO Analyst - Technology",
               "Implementation Manager", "Process Mining Analyst", "Platform Enablement Analyst",
               "Lending Platform Analyst", "Human-in-the-Loop Operations Specialist",
               "Forward-Deployed Solutions Analyst", "Business Solutions Engineer"]
FAMILY_ADJ = ["Business Intelligence Analyst", "Data Governance Analyst", "Sales Systems Analyst",
              "Partner Enablement Specialist", "Management Information Systems Analyst"]
FAMILY_OUT = ["Forward Deployed Engineer", "Enterprise Application Development Engineer", "ITSM Engineer",
              "Senior Power BI Developer", "Apprentice - Data Operations Analyst",
              "Head Corp and Risk Technology India", "Talent Acquisition Reporting & MIS Analyst"]


@pytest.mark.parametrize("title", FAMILY_CORE)
def test_job_family_core(title):
    assert classify_title(title)[0] == "core"


@pytest.mark.parametrize("title", FAMILY_ADJ)
def test_job_family_adjacent(title):
    assert classify_title(title)[0] == "adjacent"


@pytest.mark.parametrize("title", FAMILY_OUT)
def test_job_family_coding_and_junk_stay_out(title):
    assert classify_title(title)[0] == "reject"


def test_existing_wanted_titles_unchanged():
    assert classify_title("Lead AI Solutions Architect")[0] == "core"
    assert classify_title("Customer Success Manager")[0] == "core"
