r"""Browser smoke test for the web UI (headless Chromium via Playwright). Not part of `unittest discover`.

One-time setup:
    .venv\Scripts\python.exe -m pip install -r requirements-dev.txt
    .venv\Scripts\python.exe -m playwright install chromium

Run (starts its own server on a free port, stops it afterwards):
    .venv\Scripts\python.exe tests\ui_check.py [--shots DIR] [--url http://127.0.0.1:8787] [--no-sync]

It loads every page, drives the live search, tool playground, schedule/connect panels and the
"Test the server" button, and (unless --no-sync) runs a real "Reindex only" job and watches the
log stream and history update. It never registers, removes or reschedules anything.
Exit code 1 if an interaction fails or the browser logs any console/page error.
"""
import argparse
import importlib.util
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def run(base: str, shots: Path, do_sync: bool) -> list[str]:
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
            assert "indexed" in pg.locator("#log").inner_text()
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

    proc = None
    base = a.url.rstrip("/") if a.url else None
    if not base:
        port = free_port()
        base = f"http://127.0.0.1:{port}"
        proc = subprocess.Popen([sys.executable, "-m", "roku_docs.web", "--no-browser", "--port", str(port)],
                                cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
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
        errs = run(base, shots, not a.no_sync)
    except Exception as e:
        print(f"FAILED: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    finally:
        if proc:  # only the server this script started
            proc.terminate()
            proc.wait(10)
    print(f"screenshots: {shots}")
    if errs:
        print("BROWSER ERRORS:\n  " + "\n  ".join(errs), file=sys.stderr)
        return 1
    print("all good, no browser errors")
    return 0


if __name__ == "__main__":
    sys.exit(main())
