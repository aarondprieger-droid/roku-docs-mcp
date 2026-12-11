r"""Health-check tests for the roku-docs MCP server.

Launches the real server over stdio (same command as the Claude config) and
calls each tool through an MCP client. Read-only: never crawls or syncs.

Run from the roku-docs-mcp folder:
    .venv\Scripts\python.exe -m unittest discover -s tests -v
"""
import asyncio
import json
import re
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parent.parent
MIN_PAGES = 100            # sanity floor; the mirror is much larger
MAX_AGE_DAYS = 60          # warn-level staleness threshold
TOOLS = {"search_docs", "get_doc", "list_docs", "docs_status"}


# One search hit: "<slug> — <title>" followed by its URL line.
HIT = re.compile(r"^(\S+) — .+\n(https?://\S+)$", re.M)


def run(coro):
    return asyncio.run(coro)


async def _session_call(fn):
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "roku_docs.server"],
        env={"PYTHONPATH": str(ROOT), "ROKU_DOCS_LOG": "0"},  # tests must not write to the real usage log
        cwd=str(ROOT),
    )
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await asyncio.wait_for(s.initialize(), 30)
            return await asyncio.wait_for(fn(s), 60)


def with_session(fn):
    return run(_session_call(fn))


async def call(s, name, **args):
    res = await s.call_tool(name, args)
    assert not res.isError, f"{name} returned an error: {res.content}"
    return "".join(c.text for c in res.content if c.type == "text")


class ServerContract(unittest.TestCase):
    def test_starts_and_lists_exactly_the_expected_tools(self):
        async def f(s):
            return {t.name for t in (await s.list_tools()).tools}
        self.assertEqual(with_session(f), TOOLS)

    def test_every_tool_has_a_description(self):
        async def f(s):
            return [(t.name, t.description) for t in (await s.list_tools()).tools]
        for name, desc in with_session(f):
            self.assertTrue(desc and desc.strip(), f"{name} has no description")


class IndexHealth(unittest.TestCase):
    def test_index_has_pages(self):
        out = with_session(lambda s: call(s, "docs_status"))
        n = int(re.match(r"(\d+) pages indexed", out).group(1))
        self.assertGreaterEqual(n, MIN_PAGES, out)

    def test_mirror_is_not_stale(self):
        out = with_session(lambda s: call(s, "docs_status"))
        m = re.search(r"last fetch (\S+?)\.?(?:\s|$)", out)
        self.assertIsNotNone(m, out)
        self.assertNotEqual(m.group(1), "never", out)
        fetched = datetime.fromisoformat(m.group(1).replace("Z", "+00:00"))
        if fetched.tzinfo is None:
            fetched = fetched.replace(tzinfo=timezone.utc)
        age = datetime.now(timezone.utc) - fetched
        self.assertLess(age, timedelta(days=MAX_AGE_DAYS),
                        f"mirror is {age.days} days old; run refresh.cmd")


class SearchDocs(unittest.TestCase):
    def test_known_component_is_found(self):
        out = with_session(lambda s: call(s, "search_docs", query="roArray"))
        self.assertNotIn(out, ("No results.", "Empty query."))
        self.assertIn("roarray", out.lower())

    def test_hit_format_has_slug_title_url(self):
        out = with_session(lambda s: call(s, "search_docs", query="Label node"))
        self.assertTrue(HIT.search(out), out[:300])

    def test_limit_is_respected(self):
        out = with_session(lambda s: call(s, "search_docs", query="node", limit=3))
        self.assertLessEqual(len(HIT.findall(out)), 3)

    def test_empty_query_is_handled(self):
        out = with_session(lambda s: call(s, "search_docs", query="   "))
        self.assertEqual(out, "Empty query.")

    def test_nonsense_query_returns_no_results(self):
        out = with_session(lambda s: call(s, "search_docs", query="zzqxjv9987nonexistentterm"))
        self.assertEqual(out, "No results.")

    def test_fts_syntax_characters_do_not_crash(self):
        for q in ['"unbalanced', "a AND OR (", "roUrlTransfer*", "x'; DROP TABLE docs;--"]:
            with self.subTest(q=q):
                with_session(lambda s, q=q: call(s, "search_docs", query=q))


class GetDoc(unittest.TestCase):
    def test_known_slug_returns_markdown(self):
        out = with_session(lambda s: call(s, "get_doc", slug="roarray"))
        self.assertTrue(out.startswith("# "), out[:80])
        self.assertIn("Source:", out)
        self.assertGreater(len(out), 500)

    def test_full_url_form_resolves_to_same_page(self):
        async def f(s):
            a = await call(s, "get_doc", slug="roarray")
            b = await call(s, "get_doc", slug="https://developer.roku.com/docs/references/brightscript/components/roarray.md")
            return a, b
        a, b = with_session(f)
        self.assertEqual(a.splitlines()[0], b.splitlines()[0])

    def test_truncation_note_appears(self):
        out = with_session(lambda s: call(s, "get_doc", slug="roarray", max_chars=200))
        self.assertIn("[truncated at 200 of", out)

    def test_unknown_slug_is_a_clean_miss(self):
        out = with_session(lambda s: call(s, "get_doc", slug="definitely-not-a-page"))
        self.assertTrue(out.startswith("Not found:"), out)


class ListDocs(unittest.TestCase):
    def test_prefix_filters(self):
        out = with_session(lambda s: call(s, "list_docs", prefix="roa"))
        lines = out.splitlines()
        self.assertTrue(lines and out != "No matches.")
        for line in lines:
            self.assertTrue(line.startswith("roa"), line)

    def test_limit_is_respected(self):
        out = with_session(lambda s: call(s, "list_docs", limit=5))
        self.assertEqual(len(out.splitlines()), 5)

    def test_unmatched_prefix(self):
        out = with_session(lambda s: call(s, "list_docs", prefix="zzzz-none"))
        self.assertEqual(out, "No matches.")


NAV = ROOT / "data" / "nav.json"


def _nav():
    """slug -> (crumbs) from the site sidebar; deepest entry wins (category headers share a child's slug)."""
    best = {}
    for n in json.loads(NAV.read_text("utf-8")):
        if n["slug"] not in best or n["level"] > best[n["slug"]]["level"]:
            best[n["slug"]] = n
    return best


async def _indexed_slugs(s):
    return {ln.split(" — ")[0] for ln in (await call(s, "list_docs", limit=1_000_000)).splitlines()}


class NavCoverage(unittest.TestCase):
    """Every page in the site's sidebar nav must be in the mirror (known 404s excepted)."""

    # Pages the nav lists but the site serves no markdown for (learned from the crawl manifest).
    def _expected(self, section=None):
        self.assertTrue(NAV.exists(), "data/nav.json missing; run python -m roku_docs.sync")
        nav = _nav()
        if section:
            nav = {k: v for k, v in nav.items() if v["crumbs"][:1] == [section]}
        gone = set(json.loads((ROOT / "data" / "gone.json").read_text("utf-8")))             if (ROOT / "data" / "gone.json").exists() else set()
        return {k for k in nav if k not in gone}

    def _assert_covered(self, section=None):
        want = self._expected(section)
        self.assertGreater(len(want), 50, f"nav section {section!r} looks empty")
        have = with_session(_indexed_slugs)
        missing = sorted(want - have)
        self.assertFalse(missing, f"{len(missing)} nav pages not indexed: {missing[:25]}")

    def test_brightscript_section_complete(self):
        self._assert_covered("BrightScript")

    def test_scenegraph_section_complete(self):
        self._assert_covered("SceneGraph")

    def test_whole_nav_complete(self):
        self._assert_covered()

    def test_known_formerly_missing_pages_present(self):
        have = with_session(_indexed_slugs)
        for slug in ("rosgscreen", "rosgscreenevent", "ifsgscreen", "rostreamsocket",
                     "rodatagramsocket", "roaudioresource", "global-math-functions",
                     "vector2dfieldinterpolator", "xml-elements", "component-functions"):
            self.assertIn(slug, have)

    def test_get_doc_is_case_insensitive_and_shows_section(self):
        a = with_session(lambda s: call(s, "get_doc", slug="Vector2DFieldInterpolator", max_chars=300))
        self.assertTrue(a.startswith("# "), a[:80])
        b = with_session(lambda s: call(s, "get_doc", slug="roaudioplayer", max_chars=300))
        self.assertIn("Section: BrightScript > Components", b)


class LlmsCoverage(unittest.TestCase):
    """Every page in the site's own llms.txt index (saved by the crawler) must be mirrored.
    Independent of the sidebar scrape, so it still catches gaps if the nav HTML changes."""

    def test_every_published_page_is_indexed(self):
        llms_file = ROOT / "data" / "llms.json"
        self.assertTrue(llms_file.exists(), "data/llms.json missing; run python -m roku_docs.sync")
        published = set(json.loads(llms_file.read_text("utf-8")))
        self.assertGreater(len(published), 500, "llms index looks truncated")
        gone_file = ROOT / "data" / "gone.json"
        gone = set(json.loads(gone_file.read_text("utf-8"))) if gone_file.exists() else set()
        missing = sorted(published - gone - with_session(_indexed_slugs))
        self.assertFalse(missing, f"{len(missing)} published pages not indexed: {missing[:25]}")


class Consistency(unittest.TestCase):
    def test_search_hits_resolve_with_get_doc(self):
        async def f(s):
            hits = await call(s, "search_docs", query="SceneGraph", limit=5)
            slugs = [m[0] for m in HIT.findall(hits)]
            assert slugs, hits
            return [(sl, await call(s, "get_doc", slug=sl, max_chars=100)) for sl in slugs]
        for slug, doc in with_session(f):
            self.assertFalse(doc.startswith("Not found:"), f"search slug {slug} not in docs")

    def test_status_count_matches_unbounded_list(self):
        async def f(s):
            status = await call(s, "docs_status")
            listing = await call(s, "list_docs", limit=1_000_000)
            return status, listing
        status, listing = with_session(f)
        n = int(re.match(r"(\d+) pages indexed", status).group(1))
        self.assertEqual(len(listing.splitlines()), n)


if __name__ == "__main__":
    unittest.main()
