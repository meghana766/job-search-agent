"""
Daily orchestrator - the one script the scheduler runs.

Runs the whole pipeline in order, with each stage isolated so one failure
doesn't kill the rest, and logs the run to run.log.

    collect  -> pull fresh India jobs into jobs.db
    filter   -> classify against the brief -> shortlist.csv
    agent    -> AI agent researches the best candidates -> agent_report.html
    report   -> rebuild agent_report.html, even if the agent step failed
    sync     -> copy verdicts / feedback / token use to Supabase

Safety rails for scheduled runs:
  - One run at a time (run.lock). If the 11am and 6pm tasks both fire at once
    after the laptop wakes up, or you start one by hand while another is
    going, the second one just logs "[skip]" and exits.
  - Waits up to WAIT_NET_MIN minutes for internet before starting (Wi-Fi is
    often not back yet right after waking). Still no internet -> the run is
    skipped and the last shortlist / page are left exactly as they were.

Run:  python daily.py              (add --days 1 for a 24h window)

The scheduled tasks run it hidden, with no window to close by accident:
      pythonw.exe daily.py --log-file
--log-file sends everything it prints to run_console.log (pythonw has no
console to print to).
"""

import ctypes, os, socket, subprocess, sys, time, traceback
from datetime import datetime, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent
LOG  = BASE / "run.log"
LOCK = BASE / "run.lock"
CONSOLE_LOG = BASE / "run_console.log"

WAIT_NET_MIN     = 10    # how long to wait for internet before giving up
NET_CHECK_EVERY  = 20    # seconds between internet checks while waiting
AGENT_MAX_MIN    = 50    # hard cap on the AI agent (up to 30 jobs at the per-minute token limit)
SYNC_MAX_MIN     = 5     # hard cap on the Supabase copy
LOCK_MAX_HOURS   = 3     # a lock older than this is treated as left over
NET_HOSTS = [("boards-api.greenhouse.io", 443), ("api.lever.co", 443)]

try:
    # line_buffering: every printed line reaches run_console.log right away,
    # so a run that gets cut off still leaves a readable trail.
    sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
except Exception:
    pass

def redirect_output(path):
    """Send everything printed (and any error traceback) to a file, line by line.
    Used for hidden scheduled runs, where pythonw has no console."""
    f = open(path, "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = f

def log(msg):
    line = f"{datetime.now(timezone.utc).isoformat()}  {msg}"
    print(line)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")

def stage(name, fn):
    log(f"[start] {name}")
    try:
        note = fn()
        log(f"[ok]    {name}" + (f" - {note}" if isinstance(note, str) and note else ""))
        return True
    except Exception as e:
        log(f"[FAIL]  {name}: {e}")
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(traceback.format_exc() + "\n")
        return False

# ---------------------------------------------------------------- one run at a time
def _pid_alive(pid):
    """True if a process with this id is still running. Only asks Windows about
    it - never signals or touches the process."""
    try:
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, int(pid))    # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k.GetExitCodeProcess(h, ctypes.byref(code))
        k.CloseHandle(h)
        return bool(ok) and code.value == 259           # 259 = STILL_ACTIVE
    except Exception:
        return True     # can't tell -> assume it's alive; the age check still applies

def acquire_lock():
    """Return True if this run may go ahead, False if another run holds the lock."""
    for _ in range(3):
        try:
            fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, f"{os.getpid()} {datetime.now().isoformat(timespec='seconds')}".encode())
            os.close(fd)
            return True
        except FileExistsError:
            pass
        try:
            age_h = (time.time() - LOCK.stat().st_mtime) / 3600
        except FileNotFoundError:
            continue                        # it was just released - try again
        try:
            pid, started = LOCK.read_text().split()[:2]
            alive = _pid_alive(pid)
        except Exception:
            pid, started, alive = "?", "?", True   # half-written by a run starting right now
        if alive and age_h < LOCK_MAX_HOURS:
            log(f"[skip]  another run is still going (pid {pid}, started {started})")
            return False
        log(f"[info]  clearing a left-over lock (pid {pid}, started {started})")
        try:
            LOCK.unlink()
        except FileNotFoundError:
            pass
    return False

def release_lock():
    try:
        LOCK.unlink()
    except FileNotFoundError:
        pass

# ---------------------------------------------------------------- internet
def online(timeout=5):
    for host, port in NET_HOSTS:
        try:
            socket.create_connection((host, port), timeout=timeout).close()
            return True
        except OSError:
            continue
    return False

def wait_for_internet(max_min=None, every_s=None):
    max_min = WAIT_NET_MIN if max_min is None else max_min
    every_s = NET_CHECK_EVERY if every_s is None else every_s
    deadline = time.time() + max_min * 60
    waited = False
    while True:
        if online():
            if waited:
                log("[ok]    internet is back")
            return True
        if not waited:
            log(f"[wait]  no internet yet - checking every {every_s}s for up to {max_min} min")
            waited = True
        if time.time() >= deadline:
            return False
        time.sleep(every_s)

# ---------------------------------------------------------------- capped step
def run_capped(name, code, max_min):
    """Run `python -c code` in a separate process and stop it after max_min
    minutes. Returns True if it finished cleanly."""
    log(f"[start] {name} (max {max_min} min)")
    env = dict(os.environ, PYTHONUNBUFFERED="1")
    # If our output goes to a file (hidden run), hand the same file to the
    # child so its output lands in run_console.log too. Otherwise the child
    # just shares our console.
    out = None
    try:
        sys.stdout.flush()
        sys.stdout.fileno()
        out = sys.stdout
    except Exception:
        out = None
    try:
        r = subprocess.run([sys.executable, "-c", code], cwd=str(BASE), env=env,
                           stdout=out, stderr=subprocess.STDOUT if out else None,
                           timeout=max_min * 60)
    except subprocess.TimeoutExpired:
        log(f"[stop]  {name}: still running after {max_min} min - stopped it, carrying on")
        return False
    except Exception as e:
        log(f"[FAIL]  {name}: {e}")
        return False
    if r.returncode != 0:
        log(f"[FAIL]  {name}: exit code {r.returncode}")
        return False
    log(f"[ok]    {name}")
    return True

# ---------------------------------------------------------------- main
ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001

def stay_awake(on):
    """Ask Windows not to go to sleep on idle while a run is going (the 22 Dec run froze
    when the PC slept mid-agent and its tokens were lost). Closing the lid or choosing
    Sleep still sleeps the PC."""
    try:
        ctypes.windll.kernel32.SetThreadExecutionState(
            ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if on else 0))
    except Exception:
        pass

def main():
    log("===== daily run start =====")
    if not acquire_lock():
        log("===== daily run end (skipped) =====\n")
        return
    stay_awake(True)
    try:
        if not wait_for_internet():
            log(f"[skip]  still no internet after {WAIT_NET_MIN} min - run skipped, "
                "last shortlist/page left as they were")
            return
        import collect, filter_jobs
        # collect can partially fail on a flaky network; still run filter
        stage("collect", collect.main)
        stage("filter", filter_jobs.main)
        # AI agent: researches the best candidates (read-only, capped, own report).
        # A separate process, so a slow or failed agent can't hold up the rest.
        run_capped("agent", "import agent; agent.main()", AGENT_MAX_MIN)
        run_capped("report", "import agent; agent.write_report(agent.open_db())", 5)
        # Copy verdicts and feedback to Supabase. Separate process, so an
        # unreachable database can't hold up or break the run.
        run_capped("sync", "import sync; sync.main()", SYNC_MAX_MIN)
    finally:
        stay_awake(False)
        release_lock()
        log("===== daily run end =====\n")

if __name__ == "__main__":
    if "--log-file" in sys.argv:
        redirect_output(CONSOLE_LOG)
    main()
