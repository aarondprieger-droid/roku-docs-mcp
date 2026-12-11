"""CLI: python -m roku_docs.sync [--full] [--limit N] [--index-only]"""
import argparse
import sys
import time

from . import changes, crawler, indexer, runs
from .lock import SyncBusy, acquire


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--full", action="store_true", help="ignore manifest; refetch everything")
    ap.add_argument("--limit", type=int, help="max pages to fetch (testing)")
    ap.add_argument("--index-only", action="store_true")
    a = ap.parse_args()
    run = runs.Run("reindex" if a.index_only else "full" if a.full else "incremental")
    try:
        with acquire():
            with run.capture:
                stats, indexed, incomplete, found = do_sync(a, run.rec["id"], run.rec["started"])
    except SyncBusy as e:
        print(e, file=sys.stderr)
        run.finish("busy", 2, note=str(e))
        sys.exit(2)
    except BaseException as e:
        run.finish("failed", 1, note=f"{type(e).__name__}: {e}")
        raise
    code = 1 if incomplete else 0
    run.finish("incomplete" if incomplete else "ok", code, stats=stats, indexed=indexed, changes=found)
    sys.exit(code)


def do_sync(a, run_id="", started=""):
    t = time.time()
    stats, found = {}, None
    if not a.index_only:
        before = changes.snapshot()
        print("crawling...")
        stats = crawler.crawl(full=a.full, limit=a.limit)
        print("crawl:", stats)
        found = changes.compare(before, run_id, started)
    indexed = indexer.build()
    print(f"done in {time.time() - t:.0f}s")
    incomplete = bool(stats.get("failed") or stats.get("uncovered"))
    if incomplete:
        print("INCOMPLETE: some published pages failed or are missing; re-run sync.", file=sys.stderr)
    return stats, indexed, incomplete, found


if __name__ == "__main__":
    main()
