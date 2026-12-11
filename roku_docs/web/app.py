"""Local web UI for the Roku docs MCP server. Read-only phase: dashboard, search, browse, playground."""
import asyncio
import json
import re
import secrets
import threading
import time
from contextlib import asynccontextmanager
from html.parser import HTMLParser
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markdown_it import MarkdownIt
from markupsafe import Markup, escape

from .. import config as C
from .. import changes, core, coverage, runs, usage
from . import health, mcpreg, scheduler
from .cache import cache
from .jobs import KINDS, JobError, manager

HERE = Path(__file__).parent
def _prewarm():
    """Fill the slow-lookup caches at startup so the first visit to Schedule/Connect is instant."""
    for key, fn in (("sched", scheduler.info), ("code", mcpreg.code_status)):
        try:
            cache.get(key, fn)
        except Exception:
            pass


@asynccontextmanager
async def lifespan(_):
    manager.recover()  # re-adopt a sync that was running when this app last stopped
    threading.Thread(target=_prewarm, daemon=True).start()
    yield


app = FastAPI(title="Roku Docs MCP Manager", docs_url=None, redoc_url=None, lifespan=lifespan)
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


_ALLOWED = {"table", "thead", "tbody", "tfoot", "tr", "th", "td", "ul", "ol", "li", "p", "strong", "b", "em", "i",
            "code", "pre", "br", "a", "h4", "h5", "h6", "span", "div", "sub", "sup"}
_VOID = {"br"}
_MD_ESC = re.compile(r"\\([\\`*_{}\[\]()<>#+\-.!|~])")


class _HtmlCleaner(HTMLParser):
    """Re-emits an embedded HTML fragment with an allowlist of tags, no attributes except a safe href,
    and the markdown backslash-escapes the doc source left inside the HTML undone."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag not in _ALLOWED:
            return
        extra = ""
        if tag == "a":
            href = dict(attrs).get("href") or ""
            m = _LINK.match(href)
            if m:
                href = f"/doc/{core.normalize_slug(m.group(1))}{m.group(2) or ''}"
                extra = f' href="{escape(href)}"'
            elif re.match(r"https?://", href, re.I):
                extra = f' href="{escape(href)}" target="_blank" rel="noopener noreferrer"'
        self.out.append(f"<{tag}{extra}>")

    def handle_endtag(self, tag):
        if tag in _ALLOWED and tag not in _VOID:
            self.out.append(f"</{tag}>")

    def handle_data(self, data):
        self.out.append(str(escape(_MD_ESC.sub(r"\1", data))))


_TABLE_TAG = re.compile(r"<(/?)table\b[^>]*>", re.I)
_FENCE = re.compile(r"(```.*?```|~~~.*?~~~)", re.S)
_CALLOUT = re.compile(r"^(\s*>\s*)\\?\[!(NOTE|TIP|WARNING|IMPORTANT|CAUTION)\\?\]\s*$", re.M | re.I)


def _top_level_tables(text: str):
    """Yield (start, end) of each outermost <table>...</table>, so nested tables stay inside their parent."""
    depth, start = 0, 0
    for m in _TABLE_TAG.finditer(text):
        if m.group(1):
            if depth:
                depth -= 1
                if depth == 0:
                    yield start, m.end()
        else:
            if depth == 0:
                start = m.start()
            depth += 1


def _extract_html_tables(body: str):
    """Docs embed raw (even JSX-flavoured, nested) <table> HTML. Swap each for a placeholder paragraph
    and return the sanitized HTML to put back after markdown rendering. Fenced code is left alone."""
    saved: list[str] = []
    parts = _FENCE.split(body)
    for i in range(0, len(parts), 2):
        text, out, pos = parts[i], [], 0
        for s, e in _top_level_tables(text):
            c = _HtmlCleaner()
            c.feed(text[s:e].replace("\\<", "&lt;"))
            saved.append("".join(c.out))
            out += [text[pos:s], f"\n\nROKUHTMLBLOCK{len(saved) - 1}X\n\n"]
            pos = e
        parts[i] = "".join(out) + text[pos:]
    return "".join(parts), saved


def _slugify_heading(text: str) -> str:
    s = re.sub(r"[^\w\s-]", "", text.lower()).strip()
    return re.sub(r"[\s]+", "-", s) or "section"


def _anchor_headings(tokens, outline: list):
    """Give every heading an id and append {id, label, level, has_children} to `outline`, where level is the
    nesting depth (an h2 under an h1 is 1, an h3 under that h2 is 2, ...; skipped heading levels don't add depth)."""
    used: set[str] = set()
    stack: list[int] = []
    for i, t in enumerate(tokens):
        if t.type != "heading_open":
            continue
        inline = tokens[i + 1] if i + 1 < len(tokens) else None
        # Rendered text (backslash escapes resolved, emphasis/code marks dropped), not the raw markdown source.
        label = "".join(c.content if c.type in ("text", "code_inline") else " " if c.type in ("softbreak", "hardbreak")
                        else "" for c in (inline.children or [])) if inline else ""
        label = _MD_ESC.sub(r"\1", label).strip()
        base = _slugify_heading(label)
        slug, n = base, 0
        while slug in used:
            n += 1
            slug = f"{base}-{n}"
        used.add(slug)
        t.attrSet("id", slug)
        rank = int(t.tag[1])
        while stack and stack[-1] >= rank:
            stack.pop()
        outline.append({"id": slug, "label": label, "level": len(stack), "has_children": False})
        stack.append(rank)
    for a, b in zip(outline, outline[1:]):
        a["has_children"] = b["level"] > a["level"]


def render_md(body: str, outline: list | None = None) -> Markup:
    body = _CALLOUT.sub(lambda m: f"{m.group(1)}**{m.group(2).capitalize()}**  ", body)
    body, saved = _extract_html_tables(body)
    tokens = _md.parse(body)
    _rewrite_links(tokens)
    _anchor_headings(tokens, outline if outline is not None else [])
    html_out = _md.renderer.render(tokens, _md.options, {})
    for n, h in enumerate(saved):
        html_out = html_out.replace(f"<p>ROKUHTMLBLOCK{n}X</p>", f'<div class="tbl-wrap">{h}</div>')
    return Markup(html_out)


def snippet(s: str) -> Markup:
    """Plain-text a markdown snippet for display, then turn the match markers into <mark>."""
    s = re.sub(r"\[([^\]\n]*)\]\([^)\s]*\)?", r"\1", s)      # [text](url) -> text (also a cut-off tail)
    s = re.sub(r"https?://\S+", "", s)
    s = re.sub(r"(^|\s)#{1,6}\s+", r"\1", s)                     # heading marks
    s = re.sub(r"\|[\s:\-|]{3,}\|?", " ", s)                      # table separator rows
    s = re.sub(r"[|*`]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return Markup(str(escape(s)).replace("\x02", "<mark>").replace("\x03", "</mark>"))


templates.env.filters["snippet"] = snippet

# Per-launch secret. State-changing routes require it, so a random web page that makes the
# browser POST to localhost cannot start jobs (it cannot read this token: no CORS, same-origin only).
TOKEN = secrets.token_urlsafe(24)
templates.env.globals["TOKEN"] = TOKEN
templates.env.globals["alerts"] = health.alerts


def run_summary(r: dict) -> str:
    """One line for the history table."""
    st = r.get("stats") or {}
    if r["status"] == "busy":
        return "skipped: another sync was running"
    if r.get("kind") == "reindex" or not st:
        base = f"indexed {r['indexed']} pages" if r.get("indexed") is not None else (r.get("note") or "")
    else:
        base = f"{st.get('new', 0)} new, {st.get('updated', 0)} updated, {st.get('unchanged', 0)} unchanged"
        bad = [f"{st[k]} {k}" for k in ("failed", "missing", "uncovered") if st.get(k)]
        if bad:
            base += " (" + ", ".join(bad) + ")"
    return base


templates.env.filters["run_summary"] = run_summary


SLOW_SECONDS = 1.0
WEBLOG = C.DATA / "web.log"


@app.middleware("http")
async def _local_host_only(request: Request, call_next):
    """Reject non-local Host headers (DNS rebinding) before anything runs; log slow requests."""
    host = (request.headers.get("host") or "").rsplit(":", 1)[0].strip("[]")
    if host not in ("127.0.0.1", "localhost", "::1"):
        return JSONResponse({"error": "bad host"}, status_code=403)
    t0 = time.time()
    response = await call_next(request)
    dt = time.time() - t0
    if dt >= SLOW_SECONDS and not request.url.path.startswith("/sync/stream"):
        try:
            with open(WEBLOG, "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {request.method} {request.url.path} "
                        f"{response.status_code} {dt:.2f}s\n")
        except OSError:
            pass
    return response


def require_token(request: Request):
    if not secrets.compare_digest(request.headers.get("x-token", ""), TOKEN):
        raise HTTPException(403, "Missing or bad token. Reload the page.")
    origin = request.headers.get("origin")
    if origin and origin.split("://", 1)[-1] != request.headers.get("host"):
        raise HTTPException(403, "Cross-origin request refused.")


def page(request: Request, name: str, **ctx):
    return templates.TemplateResponse(request, name, ctx)


@app.exception_handler(core.IndexMissing)
async def _no_index(request: Request, exc):
    return page(request, "error.html", message=str(exc), status_code=503)


@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    last = runs.read(1)
    return page(request, "dashboard.html", s=core.status(), last_run=last[0] if last else None, active="dashboard")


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
    outline: list = []
    html = render_md(d["body"], outline)
    return page(request, "doc.html", d=d, html=html, outline=outline, changed=changes.last_changed(d["slug"]),
                active="browse")


@app.get("/doc/{slug}/diff", response_class=HTMLResponse)
def doc_diff(request: Request, slug: str):
    d = core.get_doc(slug)
    if not d:
        raise HTTPException(404, f"No such doc: {slug}")
    return page(request, "diff.html", d=d, lines=changes.diff_lines(d["slug"]), changed=changes.last_changed(d["slug"]),
                active="changes")


TOOLS = {
    "search_docs": [("query", "text", ""), ("limit", "number", "8")],
    "get_doc": [("slug", "text", ""), ("max_chars", "number", "30000")],
    "list_docs": [("prefix", "text", ""), ("limit", "number", "200")],
    "docs_status": [],
}


@app.get("/playground", response_class=HTMLResponse)
def playground(request: Request):
    return page(request, "playground.html", tools=TOOLS, active="playground")


@app.post("/playground/{tool}", response_class=HTMLResponse, dependencies=[Depends(require_token)])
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
        out = await asyncio.to_thread(getattr(server, tool), **kwargs)
    except Exception as e:  # show tool errors rather than a 500
        out = f"ERROR: {type(e).__name__}: {e}"
    return page(request, "_tool_output.html", tool=tool, kwargs=kwargs, out=out)


# ---- Sync -------------------------------------------------------------
def _job_view(request: Request, notice: str = ""):
    return page(request, "_sync_panel.html", cur=manager.current, last=manager.last,
                history=runs.read(50), kinds=KINDS, notice=notice)


@app.get("/sync", response_class=HTMLResponse)
def sync_page(request: Request):
    return page(request, "sync.html", cur=manager.current, last=manager.last,
                history=runs.read(50), kinds=KINDS, active="sync")


@app.get("/sync/panel", response_class=HTMLResponse)
def sync_panel(request: Request):
    return _job_view(request)


@app.post("/sync/start/{kind}", response_class=HTMLResponse, dependencies=[Depends(require_token)])
def sync_start(request: Request, kind: str):
    if kind not in KINDS:
        raise HTTPException(404)
    try:
        manager.start(kind)
        return _job_view(request)
    except JobError as e:
        return _job_view(request, str(e))


@app.post("/sync/cancel", response_class=HTMLResponse, dependencies=[Depends(require_token)])
def sync_cancel(request: Request):
    manager.cancel()
    return _job_view(request, "Stop requested.")


@app.get("/sync/run/{run_id}", response_class=HTMLResponse)
def sync_run(request: Request, run_id: str):
    r = runs.get(run_id)
    if not r:
        raise HTTPException(404)
    has_log = bool(r.get("job") and manager.get(r["job"]))
    return page(request, "run.html", r=r, has_log=has_log, active="sync")


@app.get("/sync/job/{job_id}", response_class=HTMLResponse)
def sync_job(request: Request, job_id: str):
    j = manager.get(job_id)
    if not j:
        raise HTTPException(404)
    return page(request, "job.html", job=j, active="sync")


@app.get("/sync/stream/{job_id}")
async def sync_stream(request: Request, job_id: str):
    j = manager.get(job_id)
    if not j:
        raise HTTPException(404)

    async def gen():
        i, idle = 0, 0
        while True:
            if await request.is_disconnected():
                return
            n = len(j.lines)
            for line in j.lines[i:n]:
                yield f"data: {json.dumps(line)}\n\n"
            idle = 0 if n > i else idle + 1
            i = n
            if idle and idle % 25 == 0:  # ~10s of silence: keep the connection (and disconnect detection) alive
                yield ": keepalive\n\n"
            if not j.running and i >= len(j.lines):
                yield f"event: done\ndata: {json.dumps({'code': j.code, 'cancelled': j.cancelled})}\n\n"
                return
            await asyncio.sleep(0.4)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


# ---- Schedule ---------------------------------------------------------
def _sched_view(request: Request, notice: str = "", ok: bool = True, force: bool = False):
    info, age = cache.get("sched", scheduler.info, ttl=30, force=force)
    return page(request, "_schedule_panel.html", i=info, age=age, days=scheduler.DAYS,
                notice=notice, ok=ok, win=scheduler.WIN)


@app.get("/schedule", response_class=HTMLResponse)
def schedule_page(request: Request):
    return page(request, "schedule.html", active="schedule")


@app.get("/schedule/panel", response_class=HTMLResponse)
def schedule_panel(request: Request, refresh: int = 0):
    return _sched_view(request, force=bool(refresh))


@app.get("/schedule/summary", response_class=HTMLResponse)
def schedule_summary(request: Request):
    info, _ = cache.get("sched", scheduler.info, ttl=30)
    return page(request, "_schedule_summary.html", i=info)


def _sched_action(request: Request, fn, *args):
    try:
        msg, ok = fn(*args), True
    except scheduler.ScheduleError as e:
        msg, ok = str(e), False
    cache.invalidate("sched")
    return _sched_view(request, msg, ok, force=True)


@app.post("/schedule/set", response_class=HTMLResponse, dependencies=[Depends(require_token)])
async def schedule_set(request: Request):
    f = await request.form()
    return await asyncio.to_thread(_sched_action, request, scheduler.install, f.get("day", ""), f.get("time", ""))


@app.post("/schedule/remove", response_class=HTMLResponse, dependencies=[Depends(require_token)])
def schedule_remove(request: Request):
    return _sched_action(request, scheduler.remove)


@app.post("/schedule/run", response_class=HTMLResponse, dependencies=[Depends(require_token)])
def schedule_run(request: Request):
    return _sched_action(request, scheduler.run_now)


# ---- MCP / Connect ----------------------------------------------------
def _connect_view(request: Request, notice: str = "", ok: bool = True, test=None, force: bool = False):
    code, age = cache.get("code", mcpreg.code_status, ttl=30, force=force)
    return page(request, "_connect_panel.html", code=code, age=age, desktop=mcpreg.desktop_status(),
                add_cmd=mcpreg.code_add_command(), snippet=mcpreg.desktop_snippet(),
                notice=notice, ok=ok, test=test)


@app.get("/connect", response_class=HTMLResponse)
def connect_page(request: Request):
    return page(request, "connect.html", active="connect")


@app.get("/connect/panel", response_class=HTMLResponse)
def connect_panel(request: Request, refresh: int = 0):
    return _connect_view(request, force=bool(refresh))


CONNECT_ACTIONS = {
    "code-register": mcpreg.code_register, "code-remove": mcpreg.code_remove,
    "desktop-register": mcpreg.desktop_register, "desktop-remove": mcpreg.desktop_remove,
}


@app.post("/connect/{action}", response_class=HTMLResponse, dependencies=[Depends(require_token)])
async def connect_action(request: Request, action: str):
    if action == "test":
        return await asyncio.to_thread(_connect_view, request, "", True, await mcpreg.test_server())
    fn = CONNECT_ACTIONS.get(action)
    if not fn:
        raise HTTPException(404)
    try:
        msg, ok = await asyncio.to_thread(fn), True
    except mcpreg.RegError as e:
        msg, ok = str(e), False
    cache.invalidate("code")
    return await asyncio.to_thread(_connect_view, request, msg, ok, None, True)


# ---- Changes & health -------------------------------------------------
@app.get("/changes", response_class=HTMLResponse)
def changes_page(request: Request):
    shown = []
    for r in runs.read(100):
        ch = r.get("changes")
        if ch and any(ch["counts"].values()):
            shown.append(r)
    slugs = {s for r in shown for k in ("new", "updated", "removed") for s in r["changes"][k]}
    titles = {}
    if slugs and core.C.DB.exists():
        con = core.db()
        try:
            marks = ",".join("?" * len(slugs))
            titles = {row["slug"]: row["title"] for row in
                      con.execute(f"SELECT slug, title FROM docs WHERE slug IN ({marks})", list(slugs))}
        finally:
            con.close()
    has_prev = {s for s in slugs if changes.last_changed(s)}
    return page(request, "changes.html", runs=shown, titles=titles, has_prev=has_prev, active="changes")


@app.get("/health", response_class=HTMLResponse)
def health_page(request: Request):
    return page(request, "health.html", c=coverage.report(), active="health")


# ---- Usage (MCP tool-call log) ----------------------------------------
def _usage_ctx(days: int) -> dict:
    days = days if days in (1, 7, 30, 90) else 7
    d = usage.daily(14)
    return {"days": days, "sum": usage.summary(days), "daily": d, "peak": max((x["n"] for x in d), default=0) or 1,
            "searches": usage.top("search_docs", days), "empty": usage.top("search_docs", days, only_empty=True),
            "missing_docs": usage.top("get_doc", days, only_empty=True), "docs": usage.top("get_doc", days, 10),
            "slow": usage.slowest(days), "recent": usage.recent(25), "paused": C.USAGE_OFF.exists(),
            "env_off": __import__("os").environ.get("ROKU_DOCS_LOG") == "0"}


@app.get("/usage", response_class=HTMLResponse)
def usage_page(request: Request, days: int = 7):
    return page(request, "usage.html", u=_usage_ctx(days), active="usage")


@app.get("/usage/recent", response_class=HTMLResponse)
def usage_recent(request: Request):
    return page(request, "_usage_recent.html", recent=usage.recent(25))


@app.post("/usage/clear", response_class=HTMLResponse, dependencies=[Depends(require_token)])
def usage_clear(request: Request):
    n = usage.clear()
    return page(request, "usage.html", u=_usage_ctx(7), notice=f"Cleared {n} logged calls.", active="usage")


@app.post("/usage/pause/{state}", response_class=HTMLResponse, dependencies=[Depends(require_token)])
def usage_pause(request: Request, state: str):
    if state not in ("on", "off"):
        raise HTTPException(404)
    usage.set_paused(state == "on")
    return page(request, "usage.html", u=_usage_ctx(7), active="usage",
                notice="Logging paused." if state == "on" else "Logging resumed.")
