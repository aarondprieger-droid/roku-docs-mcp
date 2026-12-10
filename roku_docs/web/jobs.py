"""Runs `python -m roku_docs.sync` as a subprocess, one at a time, with a live log and persisted history."""
import json
import os
import subprocess
import sys
import threading
import uuid
from datetime import datetime

from .. import config as C
from .. import lock

HISTORY = C.DATA / "jobs.json"
LOGS = C.DATA / "joblogs"
KEEP = 50

KINDS = {
    "incremental": ([], "Incremental sync"),
    "full": (["--full"], "Full sync (refetch everything)"),
    "reindex": (["--index-only"], "Reindex only"),
}


CMD = [sys.executable, "-m", "roku_docs.sync"]  # patched in tests


class Busy(RuntimeError):
    pass


class Job:
    def __init__(self, kind: str, id: str | None = None):
        self.id = id or uuid.uuid4().hex[:10]
        self.kind = kind
        self.started = datetime.now().isoformat(timespec="seconds")
        self.ended: str | None = None
        self.code: int | None = None
        self.summary = ""
        self.cancelled = False
        self.lines: list[str] = []
        self.proc: subprocess.Popen | None = None

    @property
    def running(self) -> bool:
        return self.ended is None

    def meta(self) -> dict:
        return {"id": self.id, "kind": self.kind, "started": self.started, "ended": self.ended,
                "code": self.code, "summary": self.summary, "cancelled": self.cancelled}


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
        HISTORY.write_text(json.dumps(h[:KEEP], indent=1), "utf-8")

    def get(self, job_id: str) -> Job | None:
        for j in (self.current, self.last):
            if j and j.id == job_id:
                return j
        m = next((m for m in self.history() if m["id"] == job_id), None)
        if not m:
            return None
        j = Job(m["kind"], m["id"])
        j.started, j.ended, j.code = m["started"], m["ended"], m["code"]
        j.summary, j.cancelled = m.get("summary", ""), m.get("cancelled", False)
        log = LOGS / f"{job_id}.log"
        j.lines = log.read_text("utf-8", errors="replace").splitlines() if log.exists() else []
        return j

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
            env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}
            job.proc = subprocess.Popen(
                [*CMD, *KINDS[kind][0]],
                cwd=C.ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace")
            self.current = job
        threading.Thread(target=self._pump, args=(job,), daemon=True).start()
        return job

    def cancel(self) -> bool:
        j = self.current
        if j and j.running and j.proc:
            j.cancelled = True
            j.proc.terminate()
            return True
        return False

    def _pump(self, job: Job):
        LOGS.mkdir(exist_ok=True)
        with open(LOGS / f"{job.id}.log", "w", encoding="utf-8") as f:
            for line in job.proc.stdout:
                line = line.rstrip("\r\n")
                job.lines.append(line)
                f.write(line + "\n")
                f.flush()
        job.proc.stdout.close()
        job.code = job.proc.wait()
        job.summary = " | ".join(l for l in job.lines if l.startswith(("crawl:", "indexed", "INCOMPLETE", "done in")))
        job.ended = datetime.now().isoformat(timespec="seconds")
        self._save(job)
        try:  # keep the shared log that refresh.cmd also appends to
            with open(C.DATA / "sync.log", "a", encoding="utf-8") as f:
                f.write(f"--- web {job.kind} {job.started} (exit {job.code}) ---\n" + "\n".join(job.lines) + "\n")
        except OSError:
            pass
        with self._lock:
            self.last, self.current = job, None


manager = Manager()
