"""Runs `python -m roku_docs.sync` as a subprocess, one at a time, with a live log and persisted history.

The subprocess writes straight to its log file (not a pipe), so it survives a web-app restart; the manager
follows the file and re-adopts a still-running job on startup.
"""
import json
import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime

from .. import config as C
from .. import lock, runs

HISTORY = C.DATA / "jobs.json"
LOGS = C.DATA / "joblogs"
KEEP = 50

KINDS = {
    "incremental": ([], "Incremental sync"),
    "full": (["--full"], "Full sync (refetch everything)"),
    "reindex": (["--index-only"], "Reindex only"),
}
CMD = [sys.executable, "-m", "roku_docs.sync"]  # patched in tests


def spawn_kwargs() -> dict:
    """POSIX: put the job in its own session so the whole group can be signalled."""
    return {} if sys.platform == "win32" else {"start_new_session": True}


def kill_tree(pid: int) -> bool:
    """Kill a process and all its children. On Windows the venv's python.exe is a launcher that spawns the
    real interpreter, so terminating only the launcher would leave the sync running."""
    if not pid:
        return False
    try:
        if sys.platform == "win32":
            r = subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=20)
            return r.returncode == 0
        os.killpg(os.getpgid(pid), signal.SIGTERM)
        return True
    except (OSError, subprocess.TimeoutExpired):
        return False


class JobError(RuntimeError):
    pass


class Busy(JobError):
    pass


class Job:
    def __init__(self, kind: str, id: str | None = None):
        self.id = id or uuid.uuid4().hex[:10]
        self.kind = kind
        self.started = datetime.now().isoformat(timespec="seconds")
        self.ended: str | None = None
        self.code: int | None = None
        self.pid: int | None = None       # what we launched (the launcher on Windows venvs)
        self.sync_pid: int | None = None  # the process that actually holds the sync lock
        self.summary = ""
        self.cancelled = False
        self.lines: list[str] = []
        self.proc: subprocess.Popen | None = None  # None for an adopted job

    @property
    def running(self) -> bool:
        return self.ended is None

    @property
    def logfile(self):
        return LOGS / f"{self.id}.log"

    def meta(self) -> dict:
        return {"id": self.id, "kind": self.kind, "started": self.started, "ended": self.ended,
                "code": self.code, "pid": self.pid, "sync_pid": self.sync_pid, "summary": self.summary, "cancelled": self.cancelled}

    @classmethod
    def from_meta(cls, m: dict) -> "Job":
        j = cls(m["kind"], m["id"])
        j.started, j.ended, j.code, j.pid = m["started"], m["ended"], m["code"], m.get("pid")
        j.sync_pid = m.get("sync_pid")
        j.summary, j.cancelled = m.get("summary", ""), m.get("cancelled", False)
        return j


class Manager:
    def __init__(self):
        self._lock = threading.Lock()
        self.current: Job | None = None
        self.last: Job | None = None

    # ---- history -------------------------------------------------------
    def history(self) -> list[dict]:
        try:
            return json.loads(HISTORY.read_text("utf-8"))
        except (OSError, ValueError):
            return []

    def _save(self, job: Job):
        h = [m for m in self.history() if m["id"] != job.id]
        h.insert(0, job.meta())
        for old in h[KEEP:]:
            (LOGS / f"{old['id']}.log").unlink(missing_ok=True)
        HISTORY.parent.mkdir(exist_ok=True)
        HISTORY.write_text(json.dumps(h[:KEEP], indent=1), "utf-8")

    def get(self, job_id: str) -> Job | None:
        for j in (self.current, self.last):
            if j and j.id == job_id:
                return j
        m = next((m for m in self.history() if m["id"] == job_id), None)
        if not m:
            return None
        j = Job.from_meta(m)
        if j.logfile.exists():
            j.lines = j.logfile.read_text("utf-8", errors="replace").splitlines()
        return j

    # ---- startup recovery ------------------------------------------------
    def recover(self):
        """Adopt a job that was still running when the web app last stopped; close out ones that died."""
        for m in self.history():
            if m["ended"] is not None:
                continue
            job = Job.from_meta(m)
            h = lock.holder()
            if h and not self.current and self._owns(job, h):
                self.current = job
                threading.Thread(target=self._follow, args=(job,), daemon=True).start()
            else:  # the process is gone and nobody recorded how it ended
                if job.logfile.exists():
                    job.lines = job.logfile.read_text("utf-8", errors="replace").splitlines()
                self._finish(job)

    @staticmethod
    def _owns(job: Job, holder: dict) -> bool:
        """Is the process holding the sync lock the one this job launched?"""
        pid = holder.get("pid")
        if pid in (job.pid, job.sync_pid):
            return True
        # the web app stopped before it could note the real pid: accept a lock taken since the job started
        return job.sync_pid is None and str(holder.get("started", "")) >= job.started

    # ---- running -------------------------------------------------------
    def start(self, kind: str) -> Job:
        if kind not in KINDS:
            raise ValueError(f"unknown job kind: {kind}")
        with self._lock:
            if self.current and self.current.running:
                raise Busy("A sync job is already running.")
            h = lock.holder()
            if h:
                raise Busy(f"A sync is already running outside this page (pid {h['pid']}, started {h['started']}).")
            job = Job(kind)
            LOGS.mkdir(parents=True, exist_ok=True)
            env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8",
                   "ROKU_DOCS_TRIGGER": "web", "ROKU_DOCS_JOB": job.id}
            try:
                with open(job.logfile, "wb") as out:
                    job.proc = subprocess.Popen([*CMD, *KINDS[kind][0]], cwd=C.ROOT, env=env,
                                                stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                                **spawn_kwargs())
            except OSError as e:
                job.logfile.unlink(missing_ok=True)
                raise JobError(f"Could not start the sync process: {e}")
            job.pid = job.proc.pid
            self.current = job
            self._save(job)  # recorded as running so a restarted app can find it
        threading.Thread(target=self._follow, args=(job,), daemon=True).start()
        return job

    def cancel(self) -> bool:
        j = self.current
        if not (j and j.running):
            return False
        j.cancelled = True
        ok = kill_tree(j.pid or 0)
        if j.sync_pid and j.sync_pid != j.pid:  # belt and braces: the lock holder itself
            ok = kill_tree(j.sync_pid) or ok
        return ok

    def _alive(self, job: Job) -> bool:
        if job.proc:
            return job.proc.poll() is None
        return lock._alive(job.sync_pid or job.pid or 0)

    def _note_sync_pid(self, job: Job, wait: float = 8.0):
        """Learn which process really runs the sync (it takes the lock) so a restarted app can find it."""
        end = time.time() + wait
        while time.time() < end and job.running and not job.sync_pid:
            h = lock.holder()
            if h and h.get("pid") and str(h.get("started", "")) >= job.started:
                job.sync_pid = h["pid"]
                self._save(job)
                return
            time.sleep(0.2)

    def _follow(self, job: Job):
        """Tail the job's log file until its process ends, then record the result."""
        if job.proc and not job.sync_pid:
            threading.Thread(target=self._note_sync_pid, args=(job,), daemon=True).start()
        while not job.logfile.exists():
            time.sleep(0.05)
        with open(job.logfile, encoding="utf-8", errors="replace", newline="") as f:
            buf = ""
            while True:
                alive = self._alive(job)  # sample before reading so the final read sees everything
                chunk = f.read()
                if chunk:
                    buf += chunk
                    *done, buf = buf.split("\n")
                    job.lines.extend(l.rstrip("\r") for l in done)
                elif not alive:
                    break
                else:
                    time.sleep(0.2)
            if buf:
                job.lines.append(buf.rstrip("\r"))
        job.code = job.proc.wait() if job.proc else None
        self._finish(job)

    def _finish(self, job: Job):
        if job.code is None and job.proc is None:  # adopted or orphaned: infer from the log
            if any(l.startswith("done in") for l in job.lines):
                job.code = 1 if any(l.startswith("INCOMPLETE") for l in job.lines) else 0
            else:
                job.summary = "interrupted (no exit status recorded)"
        job.summary = " | ".join(l for l in job.lines if l.startswith(("crawl:", "indexed", "INCOMPLETE", "done in"))) or job.summary
        job.ended = datetime.now().isoformat(timespec="seconds")
        self._save(job)
        if job.cancelled:
            status = "stopped"
        elif job.code == 0:
            status = "ok"
        else:
            status = "failed" if job.code else "interrupted"
        runs.append_if_missing(job.id, {   # the sync normally records itself; this covers a killed/crashed process
            "id": uuid.uuid4().hex[:10], "kind": job.kind, "trigger": "web", "job": job.id, "started": job.started,
            "ended": job.ended, "seconds": None, "code": job.code, "status": status, "stats": {}, "indexed": None,
            "changes": None, "note": job.summary, "tail": [l[:300] for l in job.lines[-40:]]})
        try:  # keep the shared log that refresh.cmd also appends to
            with open(C.DATA / "sync.log", "a", encoding="utf-8") as f:
                f.write(f"--- web {job.kind} {job.started} (exit {job.code}) ---\n" + "\n".join(job.lines) + "\n")
        except OSError:
            pass
        with self._lock:
            self.last = job
            if self.current is job:
                self.current = None


manager = Manager()
