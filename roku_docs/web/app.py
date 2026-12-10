"""Local web UI for the Roku docs MCP server. Read-only phase: dashboard, search, browse, playground."""
import re
from pathlib import Path

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markdown_it import MarkdownIt
from markupsafe import Markup, escape

from .. import config as C
from .. import core

HERE = Path(__file__).parent
app = FastAPI(title="Roku Docs MCP Manager", docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
templates = Jinja2Templates(directory=HERE / "templates")

_md = MarkdownIt("commonmark", {"html": False}).enable("table")
_LINK = re.compile(r"^(?:https://developer\.roku\.com)?/dev/docs/([\w./-]+?)(?:\.md)?(#.*)?$")


def _rewrite_links(tokens):
    for t in tokens:
        if t.type == "link_open":
            m = _LINK.match(t.attrGet("href") or "")
            if m:
                t.attrSet("href", f"/doc/{core.normalize_slug(m.group(1))}{m.group(2) or ''}")
            else:
                t.attrSet("rel", "noopener noreferrer")
                t.attrSet("target", "_blank")
        if t.children:
            _rewrite_links(t.children)


def render_md(body: str) -> Markup:
    tokens = _md.parse(body)
    _rewrite_links(tokens)
    return Markup(_md.renderer.render(tokens, _md.options, {}))


def snippet(s: str) -> Markup:
    """Escape, then turn the [[ ]] match markers into <mark>."""
    return Markup(str(escape(s)).replace("[[", "<mark>").replace("]]", "</mark>"))


templates.env.filters["snippet"] = snippet


def page(request: Request, name: str, **ctx):
    return templates.TemplateResponse(request, name, ctx)


@app.exception_handler(core.IndexMissing)
async def _no_index(request: Request, exc):
    return page(request, "error.html", message=str(exc), status_code=503)


@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    return page(request, "dashboard.html", s=core.status(), active="dashboard")


@app.get("/search", response_class=HTMLResponse)
def search(request: Request, q: str = ""):
    results = core.search(q) if q.strip() else []
    tpl = "_results.html" if request.headers.get("HX-Request") else "search.html"
    return page(request, tpl, q=q, results=results, active="search")


@app.get("/browse", response_class=HTMLResponse)
def browse(request: Request):
    return page(request, "browse.html", nav=core.nav_tree(), active="browse")


@app.get("/doc/{slug}", response_class=HTMLResponse)
def doc(request: Request, slug: str):
    d = core.get_doc(slug)
    if not d:
        raise HTTPException(404, f"No such doc: {slug}")
    return page(request, "doc.html", d=d, html=render_md(d["body"]), active="browse")


TOOLS = {
    "search_docs": [("query", "text", ""), ("limit", "number", "8")],
    "get_doc": [("slug", "text", ""), ("max_chars", "number", "30000")],
    "list_docs": [("prefix", "text", ""), ("limit", "number", "200")],
    "docs_status": [],
}


@app.get("/playground", response_class=HTMLResponse)
def playground(request: Request):
    return page(request, "playground.html", tools=TOOLS, active="playground")


@app.post("/playground/{tool}", response_class=HTMLResponse)
async def run_tool(request: Request, tool: str):
    if tool not in TOOLS:
        raise HTTPException(404)
    from .. import server  # the real MCP tool functions: output is exactly what Claude sees
    form = await request.form()
    kwargs = {}
    for name, kind, _ in TOOLS[tool]:
        v = form.get(name, "")
        if v != "":
            kwargs[name] = int(v) if kind == "number" else v
    try:
        out = getattr(server, tool)(**kwargs)
    except Exception as e:  # show tool errors rather than a 500
        out = f"ERROR: {type(e).__name__}: {e}"
    return page(request, "_tool_output.html", tool=tool, kwargs=kwargs, out=out)
