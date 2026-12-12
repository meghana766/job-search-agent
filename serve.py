"""
Opens the job page in your browser and saves Good / Bad clicks.

A click is written to Supabase (public.feedback) and also to agent.db, which is
where the agent reads your marks. If Supabase can't be reached the mark is kept
locally and the next sync copies it.

Only this computer can reach it (127.0.0.1). Close the window to stop.

Run:  python serve.py        (or double-click open_jobs.bat)
"""

import json, webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer

import agent, sync

HOST, PORT = "127.0.0.1", 8765
ADDRESS = f"{HOST}:{PORT}"

def known_job(con, uid):
    """True if uid is a job the agent judged or one collected in jobs.db."""
    if con.execute("SELECT 1 FROM verdicts WHERE uid=?", (uid,)).fetchone():
        return True
    import sqlite3
    jdb = sqlite3.connect(f"file:{agent.JOBS_DB.as_posix()}?mode=ro", uri=True)
    try:
        return jdb.execute("SELECT 1 FROM jobs WHERE uid=?", (uid,)).fetchone() is not None
    finally:
        jdb.close()

def save(uid, good, why):
    """Save one mark. Returns the message shown next to the buttons."""
    con = agent.open_db()
    try:
        if not uid or not known_job(con, uid):
            raise ValueError("unknown job")
        row = (uid, int(good), why, agent.now().isoformat())
        try:
            import psycopg
            with psycopg.connect(sync.db_url(), connect_timeout=10) as remote:
                remote.execute(
                    "insert into public.feedback (uid, good, why, at) values (%s,%s,%s,%s) "
                    "on conflict (uid) do update set good=excluded.good, why=excluded.why, "
                    "at=excluded.at", row)
            where = "saved to Supabase"
        except Exception as e:
            print(f"Supabase not reached ({type(e).__name__})")
            where = "saved on this laptop only - the next sync will copy it"
        con.execute("INSERT OR REPLACE INTO feedback VALUES (?,?,?,?)", row)
        con.commit()
        return where
    finally:
        con.close()

class Handler(BaseHTTPRequestHandler):
    def reply(self, code, body, kind="text/plain"):
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.headers.get("Host") != ADDRESS or self.path != "/":
            return self.reply(404, "not found")
        con = agent.open_db()
        try:
            agent.write_report(con)
        finally:
            con.close()
        self.reply(200, agent.REPORT.read_text(encoding="utf-8"), "text/html")

    def do_POST(self):
        # the custom header and Host check stop other websites posting marks
        if (self.headers.get("Host") != ADDRESS or self.headers.get("X-Mark") != "1"
                or self.path != "/mark"):
            return self.reply(403, "refused")
        try:
            body = json.loads(self.rfile.read(min(int(self.headers["Content-Length"]), 5000)))
            self.reply(200, save(str(body["uid"])[:300], bool(body["good"]), str(body.get("why", ""))[:200]))
        except Exception as e:
            self.reply(400, f"not saved ({type(e).__name__})")

    def log_message(self, *args):
        pass

def main():
    url = f"http://{ADDRESS}/"
    try:
        server = HTTPServer((HOST, PORT), Handler)
    except OSError:                 # already running in another window
        webbrowser.open(url)
        return
    print(f"Job page: {url}\nKeep this window open while you mark jobs. Close it when done.")
    webbrowser.open(url)
    server.serve_forever()

if __name__ == "__main__":
    main()
