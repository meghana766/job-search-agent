# Job search agent

Finds fresh India product roles on official company job boards
(Greenhouse, Lever, Ashby, SmartRecruiters, iCIMS, SuccessFactors, Workable, Workday, Oracle Recruiting) and writes a daily shortlist.

No job-site passwords or logins (only the optional Supabase copy below uses a
database password). Collecting and filtering need no API key. The AI agent
uses Groq's free plan (`GROQ_API_KEY`): it sends Groq the text of public job posts,
the short candidate description in `agent.py`, and your good / bad notes. It also
searches DuckDuckGo for company names. Don't put private details in your notes.

## Run it

Double-click `run_daily.bat`, or:

    python daily.py

Then double-click `open_jobs.bat`: it opens the job page with Good / Bad buttons.
Clicks are saved to Supabase and to `agent.db`. Keep its window open while marking. A full run takes about 10 minutes.

## What happens in a run

| Step     | Script           | What it does                                                        |
|----------|------------------|---------------------------------------------------------------------|
| collect  | `collect.py`     | Reads every company's public job feed, keeps India jobs from the last 2 days in `jobs.db` |
| filter   | `filter_jobs.py` | Applies the brief (title, experience, city) and writes `shortlist.csv` |
| agent    | `agent.py`       | AI agent researches up to 30 jobs a day (every candidate, focus roles first) and writes `agent_report.html` |
| sync     | `sync.py`        | Copies verdicts, feedback and token use from `agent.db` to Supabase (one way, nothing deleted there). Needs `psycopg[binary]` and the `SUPABASE_DB_URL` user variable |

Each step is isolated: if one fails, the others still run. `run.log` records every
run; `run_console.log` has everything the scheduled runs printed.

Before it starts, a run waits up to 10 minutes for internet (skips the run if
there's none, leaving the last page as it was), and only one run can go at a
time (`run.lock`) - a second one logs `[skip]` and exits. If the internet drops
partway through, collect pauses (checking every 20 s for up to 10 minutes),
retries the board it was on and carries on; if it's still down, collect stops
and the remaining boards are picked up by the next run. `run.log` notes either
case on the `[ok] collect` line.

## The AI agent

`agent.py` takes the best candidates and lets a model (Groq, `gpt-oss-120b`) decide
which tools to use - read the job, look at the company's other jobs, search the web
for the company, check your past feedback - until it can give a verdict: apply,
maybe or skip. It can only read and recommend. The code enforces the limits: steps
and tokens, your years rule, a word-for-word quote for any experience figure, and an
employer check before "apply". The code also reads the posting's own years and, if the
model's figure is lower, asks again and then caps the job at "maybe". Jobs requiring an MBA go on their own list, and so do jobs whose pay is stated or
likely under 25 LPA (the agent can search salary sites for the role); analyst
roles are listed last.

    python agent.py                  # research now
    python agent.py --list           # latest verdicts and their numbers
    python agent.py --good 12        # teach it; also: --bad 12 "too much sales"
    python agent.py --eval           # how often it agrees with your marks

Candidate description and instructions: `GOAL` in `agent.py`. Verdicts, feedback and
token use are kept in `agent.db`.

## Useful commands

    python eval_titles.py          # check the title rules still catch the 6 reference roles

## Adding many companies at once

    python find_boards.py          # finds boards in Common Crawl, checks for India jobs
    python find_boards.py --add    # adds the rows marked "add" in new_boards_review.csv

The first command only writes `new_boards_review.csv`; change its `decision`
column if you disagree, then run the second. Interrupted runs carry on from
`find_boards_cache.json`. Common Crawl has almost nothing for Lever.

Boards are collected in parallel (`PER_ATS` per platform). `run.log` shows how
many boards were reached on the `[ok] collect` line.

SuccessFactors: feeds with no usable date count a job as posted on the day it
was first seen; jobs already there on the first visit are not shown.

The Task Scheduler task `JobSearchAgent Grow` runs `grow.py` every 2 days at
12:00. It runs the finder and adds up to 50 boards marked "add" that have a
matching title (`MAX_ADD` in `grow.py`). Output is in `grow.log`, the latest
additions in `grow_added.csv`, and the previous list in
`companies_before_grow.csv`.

## Changing the brief

All rules live at the top of `filter_jobs.py`: cities, title patterns, and the
experience cut-offs. Any job asking 5+ years is dropped (`REJECT_AT_YEARS`); 4
years is kept and marked "stretch". Senior / Lead / Principal / Staff / Group
titles aren't dropped for their title - their description is read and they are
dropped at 4+ years (`SENIOR_REJECT_AT_YEARS`). Director / VP / Head of are
dropped by title.
Technical / RPA / AI / agentic / automation + product or program + manager /
owner / lead, in any word order, is core and listed first (`_TOP_Q`, `is_top`).
Software engineering titles are always dropped (`is_swe`); product operations
stays. First-choice locations: Bengaluru (or "Karnataka" alone), Pune, Mumbai,
Hyderabad and remote India. Recruiters and test boards are blocked by
`BLOCKLIST` in `collect.py`.
`LAST_DAYS` in `collect.py` and `filter_jobs.py` sets how far back to look.

## Runs automatically every day

Two Windows Task Scheduler tasks run it at 11:00 and 18:00:
`JobSearchAgent 11AM` and `JobSearchAgent 6PM`. Each one runs, hidden (no window):

    pythonw.exe daily.py --log-file

They run on battery too, catch up a run the laptop missed (it was off or
asleep) as soon as it's back, and are stopped if a run takes over 2 hours.
They only run while you are logged in, and they don't wake the laptop.

    schtasks /run /tn "JobSearchAgent 6PM"                 # run one now
    schtasks /query /tn "JobSearchAgent 6PM" /v /fo LIST   # status, last result
    Get-Content run.log -Tail 20                           # what the last runs did
    schtasks /delete /tn "JobSearchAgent 6PM" /f           # remove one

## Known limits

- Collecting and filtering are rules only. Odd titles can slip through or get missed; check
  `shortlist.csv` reasons if something looks wrong.
- SmartRecruiters' list feed carries no description, so `collect.py` fetches
  each recent SmartRecruiters job's description separately (once per job).
- iCIMS has no public job API. `collect.py` reads the company's public careers
  pages: the list for title and location, then each new India job's own page
  once for its posting date and description (cached in `jobs.db`). If iCIMS
  changes its page layout, this part can break. Some companies (e.g. Atlassian)
  send their iCIMS list to their own careers site; those can't be read this way
  and are listed in `pruned.csv`. `audit.py --days` doesn't count iCIMS jobs
  (their dates come from the job pages); plain `audit.py` does.

## Workday, Workable and Oracle

Identifiers: Workday `tenant.wd5/SiteName`, Workable `company-name`, Oracle `host/SiteNumber`. Workday and Oracle open each recent job's own page for its date and text; both and Workable answer HTTP 429 when asked too fast, so a failed board is retried on the next run. `python check_only.py` checks boards already found (slow for Workday) and rewrites `new_boards_review.csv` without reading Common Crawl.

