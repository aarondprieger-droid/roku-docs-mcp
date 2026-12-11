r"""Browser smoke test for the web UI (headless Chromium via Playwright). Not part of `unittest discover`.

One-time setup:
    .venv\Scripts\python.exe -m pip install -r requirements-dev.txt
    .venv\Scripts\python.exe -m playwright install chromium

Run (starts its own server on a free port, stops it afterwards):
    .venv\Scripts\python.exe tests\ui_check.py [--shots DIR] [--url http://127.0.0.1:8787] [--no-sync]

By default it works on a scratch COPY of data/ (ROKU_DOCS_DATA), seeded with demo history (scheduled / failed /
stopped / busy runs, page changes with a diff, logged tool calls), so your real data, jobs and sync lock are never
touched. It loads every page, drives live search, the playground, the schedule/connect panels and "Test the
server", and (unless --no-sync) runs a real "Reindex only" job on the copy and watches the log stream and history
update. With --url it only reads an already-running server (no seeding, no sync). It never registers, removes or
reschedules anything. Exit code 1 if an interaction fails or the browser logs any console/page error.
"""
import argparse
import importlib.util
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
COPY = ("index.db", "nav.json", "manifest.json", "gone.json", "llms.json")


def make_scratch(real: Path) -> Path:
    """Copy what the UI needs into a temp data dir and seed demo history. Runs before roku_docs is imported."""
    d = Path(tempfile.mkdtemp(prefix="roku-docs-data-"))
    for f in COPY:
        if (real / f).exists():
            shutil.copy2(real / f, d / f)
    shutil.copytree(real / "pages", d / "pages")
    return d


def seed(d: Path):
    """Demo history, written through the real modules so the formats stay honest."""
    os.environ["ROKU_DOCS_DATA"] = str(d)
    from roku_docs import changes, runs, usage
    page = d / "pages" / "roarray.md"
    now_text = page.read_text("utf-8")
    prev = changes.C.PREV
    prev.mkdir(exist_ok=True)
    (prev / "roarray.md").write_text(now_text.replace("Indexed collection", "An indexed collection", 1)
                                     .replace("dynamic resizing", "automatic resizing", 1), "utf-8")
    (prev / "_index.json").write_text('{"roarray": {"run": "demo1", "at": "2026-12-06T03:00:12"}}', "utf-8")
    ok = runs.Run("incremental", trigger="scheduled")
    ok.rec["started"] = "2026-12-06T03:00:00"
    ok.capture.feed("crawling...\ncrawl: {'new': 1, 'updated': 1, 'unchanged': 1090}\nindexed 1092 pages\ndone in 1380s\n")
    ok.finish("ok", 0, stats={"new": 1, "updated": 1, "unchanged": 1090, "failed": 0}, indexed=1092,
              changes={"new": ["abstract-nodes"], "updated": ["roarray"], "removed": [],
                       "counts": {"new": 1, "updated": 1, "removed": 0}, "truncated": False})
    runs.Run("full", trigger="cli").finish("busy", 2, note="Another sync is running.")
    runs.Run("incremental", trigger="web").finish("stopped", 1)
    bad = runs.Run("incremental", trigger="scheduled")
    bad.capture.feed("crawling...\nhttpx.ConnectError: network is unreachable\n")
    bad.finish("failed", 1, note="ConnectError: network is unreachable")
    usage.ACTIVE = True
    for tool, q, hits in [("search_docs", "roUrlTransfer", 8), ("search_docs", "roUrlTransfer", 8), ("search_docs", "ecp keypress", 5),
                          ("search_docs", "rokucast nonsense", 0), ("search_docs", "rokucast nonsense", 0),
                          ("get_doc", "roarray", 1), ("get_doc", "roarray", 1), ("get_doc", "ghost-page", 0), ("list_docs", "ro", 12)]:
        t0 = usage.begin()
        usage.note(hits)
        usage.finish(tool, {"query" if tool == "search_docs" else "slug" if tool == "get_doc" else "prefix": q}, t0, None,
                     "claude-code" if hits else "claude-desktop")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def run(base: str, shots: Path, do_sync: bool, seeded: bool) -> list[str]:
    from playwright.sync_api import sync_playwright

    errs: list[str] = []
    with sync_playwright() as p:
        br = p.chromium.launch()
        pg = br.new_page(viewport={"width": 1200, "height": 800})
        pg.on("console", lambda m: errs.append(f"console.{m.type}: {m.text}") if m.type in ("error", "warning") else None)
        pg.on("pageerror", lambda e: errs.append(f"pageerror: {e}"))
        pg.on("requestfailed", lambda r: errs.append(f"requestfailed: {r.url}"))
        shot = lambda n: pg.screenshot(path=str(shots / f"{n}.png"))

        def step(name):
            print(f"  ok  {name}")

        pg.goto(base)
        pg.wait_for_selector(".cards")
        pg.wait_for_function("!document.querySelector('.cards .card.muted')", timeout=30000)  # lazy schedule card replaced its placeholder
        shot("dashboard"); step("dashboard + schedule card")

        pg.goto(base + "/search")
        pg.fill("input.big", "roUrlTransfer")
        pg.wait_for_selector(".results li")
        assert "q=roUrlTransfer" in pg.url, pg.url
        assert pg.locator(".results mark").count() > 0
        assert "](" not in pg.locator(".results").inner_text(), "raw markdown in snippets"
        shot("search"); step("live search + highlighted plain-text snippets")

        pg.goto(base + "/browse"); shot("browse")
        pg.goto(base + "/doc/roarray")
        assert pg.locator("article h1").first.inner_text() == "roArray"
        shot("doc"); step("browse + doc page")

        pg.goto(base + "/playground")
        pg.locator("form.tool", has_text="docs_status").get_by_role("button", name="Run").click()
        pg.wait_for_selector("#out-docs_status pre")
        assert "pages indexed" in pg.locator("#out-docs_status pre").inner_text()
        shot("playground"); step("playground")

        pg.goto(base + "/schedule")
        pg.wait_for_selector("#sched .card"); shot("schedule"); step("schedule panel")

        if seeded:
            pg.goto(base + "/sync")
            pg.wait_for_selector(".hist")
            hist = pg.locator(".hist").inner_text()
            for want in ("scheduled", "cli", "web", "busy", "stopped", "failed"):
                assert want in hist, f"sync history is missing a {want!r} row"
            assert pg.locator(".banner.warn").count() >= 1, "failed last run should raise a banner"
            shot("sync-history"); step("sync history (all triggers) + failure banner")
            pg.locator(".hist a").nth(3).click()   # the oldest of the four seeded rows: the ok scheduled run
            pg.wait_for_selector("pre.out")
            shot("run-detail"); step("run detail page")

            pg.goto(base + "/changes")
            assert "1 new" in pg.locator("details").first.inner_text()
            pg.get_by_role("link", name="diff").first.click()
            pg.wait_for_selector(".diff .dadd")
            assert pg.locator(".diff .ddel").count() >= 1
            shot("diff"); step("changes timeline + page diff")
            pg.goto(base + "/doc/roarray"); assert "View what changed" in pg.content()

            pg.goto(base + "/health")
            assert "Complete" in pg.locator("p.ok, p.warn").first.inner_text(), "mirror should be complete in the copy"
            shot("health"); step("crawl health")

            pg.goto(base + "/usage")
            txt = pg.locator("main").inner_text()
            assert "rokucast nonsense" in txt and "ghost-page" in txt and "claude-code" in txt
            shot("usage"); step("usage: zero-result queries, missing docs, clients")
        else:
            for u in ("/changes", "/health", "/usage"):
                pg.goto(base + u); pg.wait_for_selector("h1"); step(f"{u} loads")

        pg.goto(base + "/connect")
        pg.wait_for_selector("#connect .card")
        pg.get_by_role("button", name="Run test").click()
        pg.wait_for_selector("#connect p.ok, #connect p.warn", timeout=60000)
        assert pg.locator("#connect p.ok").count() == 1, pg.locator("#connect p.warn").all_inner_texts()
        shot("connect-test"); step("connect panel + server test")

        if do_sync:
            pg.goto(base + "/sync")
            pg.wait_for_selector("#sync-panel")
            pg.on("dialog", lambda d: d.dismiss())
            pg.get_by_role("button", name="Reindex only").click()
            pg.wait_for_selector("#log")
            pg.wait_for_function("(document.getElementById('log-status')||{}).textContent?.startsWith('Finished')", timeout=60000)
            log_text = pg.locator("#log").inner_text()
            if "indexed" not in log_text:
                shot("FAILED-sync")
                raise AssertionError(f"reindex log has no 'indexed' line. Log was: {log_text!r}; status: {pg.locator('#log-status').inner_text()!r}")
            pg.wait_for_function("document.querySelectorAll('.hist tr').length > 1 && !document.querySelector('#sync-panel button[disabled]')", timeout=15000)
            shot("sync"); step("sync: live log, then history + buttons refresh")
        br.close()
    return errs


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", help="test an already-running server instead of starting one")
    ap.add_argument("--shots", help="screenshot folder (default: a temp folder)")
    ap.add_argument("--no-sync", action="store_true", help="skip the real reindex job")
    a = ap.parse_args()
    if importlib.util.find_spec("playwright") is None:
        print("Playwright is not installed; see the setup lines at the top of this file.", file=sys.stderr)
        return 2
    shots = Path(a.shots) if a.shots else Path(tempfile.mkdtemp(prefix="roku-docs-ui-"))
    shots.mkdir(parents=True, exist_ok=True)

    proc = scratch = None
    base = a.url.rstrip("/") if a.url else None
    if not base:
        scratch = make_scratch(ROOT / "data")
        seed(scratch)
        port = free_port()
        base = f"http://127.0.0.1:{port}"
        proc = subprocess.Popen([sys.executable, "-m", "roku_docs.web", "--no-browser", "--port", str(port)],
                                cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                env={**os.environ, "ROKU_DOCS_DATA": str(scratch)})
        for _ in range(60):
            try:
                urllib.request.urlopen(base + "/", timeout=1).read()
                break
            except OSError:
                time.sleep(0.25)
        else:
            proc.kill()
            print("server did not start", file=sys.stderr)
            return 1
    try:
        print(f"UI check against {base}")
        errs = run(base, shots, not a.no_sync and bool(scratch), bool(scratch))
    except Exception as e:
        print(f"FAILED: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    finally:
        if proc:  # only the server this script started
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()
        if scratch:
            shutil.rmtree(scratch, ignore_errors=True)
    print(f"screenshots: {shots}")
    if errs:
        print("BROWSER ERRORS:\n  " + "\n  ".join(errs), file=sys.stderr)
        return 1
    print("all good, no browser errors")
    return 0


if __name__ == "__main__":
    sys.exit(main())
