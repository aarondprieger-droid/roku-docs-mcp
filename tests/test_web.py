r"""Tests for the web UI (read-only phase). Uses the real local index; skipped if absent."""
import unittest

from roku_docs import config as C

try:
    from fastapi.testclient import TestClient
    from roku_docs.web.app import TOKEN, app, render_md, snippet
except ImportError:  # web deps not installed
    app = None


@unittest.skipIf(app is None or not C.DB.exists(), "web deps or index missing")
class WebTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = TestClient(app, base_url="http://127.0.0.1:8787")

    def test_pages_render(self):
        for u in ("/", "/browse", "/playground", "/search?q=roarray"):
            self.assertEqual(self.c.get(u).status_code, 200, u)

    def test_search_hits_and_htmx_fragment(self):
        r = self.c.get("/search?q=roUrlTransfer", headers={"HX-Request": "true"})
        self.assertIn("/doc/rourltransfer", r.text)
        self.assertNotIn("<html", r.text)

    def test_search_escapes_html(self):
        self.assertNotIn("<script>alert", self.c.get("/search?q=<script>alert(1)</script>").text)

    def test_doc_and_404(self):
        self.assertEqual(self.c.get("/doc/roarray").status_code, 200)
        self.assertEqual(self.c.get("/doc/does-not-exist").status_code, 404)

    def test_playground_matches_mcp_output(self):
        r = self.c.post("/playground/docs_status", headers={"x-token": TOKEN})
        self.assertIn("pages indexed", r.text)
        self.assertEqual(self.c.post("/playground/rm_rf", headers={"x-token": TOKEN}).status_code, 404)
        self.assertEqual(self.c.post("/playground/docs_status").status_code, 403)

    def test_markdown_links_rewritten_and_html_escaped(self):
        h = str(render_md("[x](https://developer.roku.com/dev/docs/roarray.md#a) <b>raw</b> [y](https://e.com)"))
        self.assertIn('href="/doc/roarray#a"', h)
        self.assertIn("&lt;b&gt;", h)
        self.assertIn('target="_blank"', h)

    def test_snippet_is_plain_text_with_marks(self):
        raw = "# \x02roUrlTransfer\x03 Transfers <b>x</b> see [the docs](https://developer.roku.com/dev/docs/a) | :--- | **bold** [cut](https://dev"
        h = str(snippet(raw))
        self.assertIn("<mark>roUrlTransfer</mark>", h)
        self.assertIn("&lt;b&gt;", h)
        for junk in ("](", "http", "# ", "|", "**", ":---"):
            self.assertNotIn(junk, h)
        self.assertIn("the docs", h)
