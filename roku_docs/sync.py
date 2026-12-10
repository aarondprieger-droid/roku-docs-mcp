"""CLI: python -m roku_docs.sync [--full] [--limit N] [--index-only]"""
import argparse
import time

from . import crawler, indexer


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--full", action="store_true", help="ignore manifest; refetch everything")
    ap.add_argument("--limit", type=int, help="max pages to fetch (testing)")
    ap.add_argument("--index-only", action="store_true")
    a = ap.parse_args()
    t = time.time()
    if not a.index_only:
        print("crawling...")
        print("crawl:", crawler.crawl(full=a.full, limit=a.limit))
    indexer.build()
    print(f"done in {time.time() - t:.0f}s")


if __name__ == "__main__":
    main()
