"""Small stale-while-revalidate cache for slow lookups (PowerShell / `claude` CLI calls).

get() returns (value, age_seconds). A fresh entry is returned as is. An expired one is returned
immediately and refreshed in the background, so switching tabs never waits on a slow call after the
first. Concurrent callers for the same key share one computation.
"""
import threading
import time


class Cache:
    def __init__(self):
        self._d: dict = {}
        self._lock = threading.Lock()
        self._key_locks: dict = {}
        self._refreshing: set = set()
        self._gen: dict = {}

    def _klock(self, key):
        with self._lock:
            return self._key_locks.setdefault(key, threading.Lock())

    def _compute(self, key, fn):
        gen = self._gen.get(key, 0)
        with self._klock(key):
            if self._gen.get(key, 0) != gen:  # another caller finished a computation while we waited
                e = self._d[key]
                return e[0], time.time() - e[1]
            val = fn()
            self._d[key] = (val, time.time())
            self._gen[key] = gen + 1
            return val, 0.0

    def get(self, key, fn, ttl: float = 30, force: bool = False):
        e = self._d.get(key)
        if e and not force:
            age = time.time() - e[1]
            if age > ttl:
                self._refresh_async(key, fn)
            return e[0], age
        return self._compute(key, fn)

    def _refresh_async(self, key, fn):
        with self._lock:
            if key in self._refreshing:
                return
            self._refreshing.add(key)

        def run():
            try:
                self._compute(key, fn)
            except Exception:
                pass  # keep serving the stale value
            finally:
                with self._lock:
                    self._refreshing.discard(key)
        threading.Thread(target=run, daemon=True).start()

    def peek(self, key):
        """The cached value if any, never computing."""
        e = self._d.get(key)
        return e[0] if e else None

    def invalidate(self, *keys):
        with self._lock:
            for k in keys:
                self._d.pop(k, None)

    def clear(self):
        with self._lock:
            self._d.clear()


cache = Cache()
