"""Single-instance lock for sync runs (CLI, scheduled task and web UI all use it)."""
import json
import os
import sys
from datetime import datetime

from . import config as C

LOCK = C.DATA / "sync.lock"


def _alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, 0, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k.GetExitCodeProcess(h, ctypes.byref(code))
        k.CloseHandle(h)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def holder() -> dict | None:
    """The live process holding the lock ({'pid', 'started', 'cmd'}), or None. Clears stale locks."""
    try:
        info = json.loads(LOCK.read_text("utf-8"))
    except (OSError, ValueError):
        if LOCK.exists():  # unreadable/corrupt, or mid-write by another process
            return None if _is_old(LOCK) else {"pid": 0, "started": "", "cmd": ""}
        return None
    if _alive(int(info.get("pid", 0))):
        return info
    LOCK.unlink(missing_ok=True)
    return None


def _is_old(p) -> bool:
    import time
    try:
        return time.time() - p.stat().st_mtime > 10
    except OSError:
        return True


class SyncBusy(RuntimeError):
    pass


class acquire:
    """with acquire(): ...  Raises SyncBusy if another sync holds the lock."""

    def __enter__(self):
        C.DATA.mkdir(exist_ok=True)
        for _ in range(2):
            try:
                fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                h = holder()
                if h:
                    raise SyncBusy(f"Another sync is running (pid {h['pid']}, started {h['started']}).")
                continue  # stale lock was cleared: retry once
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"pid": os.getpid(), "started": datetime.now().isoformat(timespec="seconds"),
                           "cmd": " ".join(sys.argv)}, f)
            return self
        raise SyncBusy("Could not acquire the sync lock.")

    def __exit__(self, *exc):
        try:
            if json.loads(LOCK.read_text("utf-8")).get("pid") == os.getpid():
                LOCK.unlink(missing_ok=True)
        except (OSError, ValueError):
            pass
