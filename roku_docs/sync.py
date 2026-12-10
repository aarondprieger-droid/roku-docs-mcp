"""CLI: python -m roku_docs.sync [--full] [--limit N] [--index-only]"""
import argparse
import sys
import time

from . import crawler, indexer
from .lock import SyncBusy, acquire


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--full", action="store_true", help="ignore manifest; refetch everything")
    ap.add_argument("--limit", type=int, help="max pages to fetch (testing)")
    ap.add_argument("--index-only", action="store_true")
    a = ap.parse_args()
    try:
        with acquire():
            run(a)
    except SyncBusy as e:
        print(e, file=sys.stderr)
        sys.exit(2)


def run(a):
    t = time.time()
    stats = {}
    if not a.index_only:
        print("crawling...")
        stats = crawler.crawl(full=a.full, limit=a.limit)
        print("crawl:", stats)
    indexer.build()
    print(f"done in {time.time() - t:.0f}s")
    if stats.get("failed") or stats.get("uncovered"):
        print("INCOMPLETE: some published pages failed or are missing; re-run sync.", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
