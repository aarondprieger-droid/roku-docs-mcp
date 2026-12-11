r"""Tests for the stale-while-revalidate cache that keeps slow tab loads (PowerShell / claude CLI) off the hot path."""
import threading
import time
import unittest

from roku_docs.web.cache import Cache


class CacheTests(unittest.TestCase):
    def test_fresh_value_not_recomputed(self):
        c, n = Cache(), []
        f = lambda: n.append(1) or len(n)
        self.assertEqual(c.get("k", f)[0], 1)
        self.assertEqual(c.get("k", f)[0], 1)
        self.assertEqual(len(n), 1)

    def test_force_recomputes(self):
        c, n = Cache(), []
        f = lambda: n.append(1) or len(n)
        c.get("k", f)
        self.assertEqual(c.get("k", f, force=True)[0], 2)

    def test_stale_value_returned_instantly_and_refreshed_in_background(self):
        c = Cache()
        slow = threading.Event()
        calls = []

        def f():
            calls.append(1)
            if len(calls) > 1:
                slow.wait(5)  # the refresh is slow...
            return len(calls)
        c.get("k", f, ttl=0.05)
        time.sleep(0.1)
        t0 = time.time()
        val, age = c.get("k", f, ttl=0.05)
        self.assertEqual(val, 1)              # ...but the stale value comes back at once
        self.assertLess(time.time() - t0, 0.5)
        self.assertGreater(age, 0.05)
        slow.set()
        end = time.time() + 5
        while c.get("k", f, ttl=60)[0] != 2 and time.time() < end:
            time.sleep(0.05)
        self.assertEqual(c.get("k", f, ttl=60)[0], 2)

    def test_concurrent_cold_callers_share_one_computation(self):
        c, n = Cache(), []

        def f():
            n.append(1)
            time.sleep(0.3)
            return "v"
        threads = [threading.Thread(target=c.get, args=("k", f)) for _ in range(6)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(len(n), 1)

    def test_invalidate(self):
        c, n = Cache(), []
        f = lambda: n.append(1) or len(n)
        c.get("k", f)
        c.invalidate("k")
        self.assertEqual(c.get("k", f)[0], 2)

    def test_refresh_failure_keeps_serving_stale(self):
        c = Cache()
        state = {"fail": False}

        def f():
            if state["fail"]:
                raise RuntimeError("boom")
            return "ok"
        c.get("k", f, ttl=0.01)
        state["fail"] = True
        time.sleep(0.05)
        self.assertEqual(c.get("k", f, ttl=0.01)[0], "ok")
        time.sleep(0.2)
        self.assertEqual(c.get("k", f, ttl=0.01)[0], "ok")
