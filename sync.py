"""
Copy the agent's verdicts, feedback and token use from agent.db to Supabase.

One way only: agent.db stays the main copy and is opened read-only. New and
changed rows are copied; nothing is ever deleted in Supabase.

Needs the SUPABASE_DB_URL user environment variable and `psycopg[binary]`.

Run:  python sync.py
"""

import os, sqlite3, sys
from pathlib import Path

DB = Path(__file__).resolve().parent / "agent.db"

# local table -> (Supabase table, key column, columns with their Postgres types)
TABLES = {
    "verdicts": ("verdicts", "uid", """uid text, id bigint, company text, title text,
        location text, posted_at text, url text, verdict text, score int,
        min_years double precision, years_note text, recruiter int, ai_related int,
        reason text, concern text, steps text, tokens int, model text, judged_at text,
        pay text, pay_note text"""),
    "feedback": ("feedback", "uid", "uid text, good int, why text, at text"),
    "usage":    ("usage", "local_id", "local_id bigint, at text, tokens int"),
}

def db_url():
    """The saved user variable first, so a changed password is picked up even by
    a process started before the change."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            return winreg.QueryValueEx(k, "SUPABASE_DB_URL")[0]
    except (ImportError, OSError):
        return os.environ.get("SUPABASE_DB_URL")

def main():
    url = db_url()
    if not url:
        sys.exit("sync: SUPABASE_DB_URL is not set")
    import psycopg

    local = sqlite3.connect(DB.as_uri() + "?mode=ro", uri=True)
    try:
        # one transaction: either everything is copied or nothing changes
        with psycopg.connect(url, connect_timeout=15) as remote:
            for source, (table, key, spec) in TABLES.items():
                cols = [c.split()[0] for c in spec.split(",")]
                remote.execute(f"create table if not exists public.{table} "
                               f"({spec}, primary key ({key}))")
                for col in spec.split(","):       # columns added later reach older tables too
                    remote.execute(f"alter table public.{table} add column if not exists {col.strip()}")
                # no policies: Supabase's public API keys can't read or write
                remote.execute(f"alter table public.{table} enable row level security")

                select = ", ".join("rowid" if c == "local_id" else f'"{c}"' for c in cols)
                rows = local.execute(f'select {select} from "{source}"').fetchall()
                rest = [c for c in cols if c != key]
                with remote.cursor() as cur:
                    cur.executemany(
                        f"insert into public.{table} as t ({', '.join(cols)}) "
                        f"values ({', '.join(['%s'] * len(cols))}) "
                        f"on conflict ({key}) do update set "
                        + ", ".join(f"{c} = excluded.{c}" for c in rest)
                        + f" where ({', '.join('t.' + c for c in rest)}) is distinct from "
                          f"({', '.join('excluded.' + c for c in rest)})",
                        rows)
                    changed = max(cur.rowcount, 0)
                total = remote.execute(f"select count(*) from public.{table}").fetchone()[0]
                print(f"sync: {table}: {len(rows)} local, {changed} new or changed, "
                      f"{total} in Supabase")
    except psycopg.Error as e:
        # keep the password out of the logs
        msg = (str(e).splitlines() or [type(e).__name__])[0].replace(url, "<url>")
        sys.exit(f"sync: failed - {msg}")
    finally:
        local.close()

if __name__ == "__main__":
    main()
