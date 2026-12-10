"""Local web UI for the Roku docs MCP server. Read-only phase: dashboard, search, browse, playground."""
import asyncio
import json
import re
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markdown_it import MarkdownIt
from markupsafe import Markup, escape

from .. import core
from . import mcpreg, scheduler
from .jobs import KINDS, JobError, manager

HERE = Path(__file__).parent
@asynccontextmanager
async def lifespan(_):
    manager.recover()  # re-adopt a sync that was running when this app last stopped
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


def render_md(body: str) -> Markup:
    tokens = _md.parse(body)
    _rewrite_links(tokens)
    return Markup(_md.renderer.render(tokens, _md.options, {}))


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


@app.middleware("http")
async def _local_host_only(request: Request, call_next):
    """Reject non-local Host headers (DNS rebinding) before anything runs."""
    host = (request.headers.get("host") or "").rsplit(":", 1)[0].strip("[]")
    if host not in ("127.0.0.1", "localhost", "::1"):
        return JSONResponse({"error": "bad host"}, status_code=403)
    return await call_next(request)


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
        out = getattr(server, tool)(**kwargs)
    except Exception as e:  # show tool errors rather than a 500
        out = f"ERROR: {type(e).__name__}: {e}"
    return page(request, "_tool_output.html", tool=tool, kwargs=kwargs, out=out)


# ---- Sync -------------------------------------------------------------
def _job_view(request: Request, notice: str = ""):
    return page(request, "_sync_panel.html", cur=manager.current, last=manager.last,
                history=manager.history(), kinds=KINDS, notice=notice)


@app.get("/sync", response_class=HTMLResponse)
def sync_page(request: Request):
    return page(request, "sync.html", cur=manager.current, last=manager.last,
                history=manager.history(), kinds=KINDS, active="sync")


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


@app.get("/sync/job/{job_id}", response_class=HTMLResponse)
def sync_job(request: Request, job_id: str):
    j = manager.get(job_id)
    if not j:
        raise HTTPException(404)
    return page(request, "job.html", job=j, active="sync")


@app.get("/sync/stream/{job_id}")
async def sync_stream(job_id: str):
    j = manager.get(job_id)
    if not j:
        raise HTTPException(404)

    async def gen():
        i = 0
        while True:
            n = len(j.lines)
            for line in j.lines[i:n]:
                yield f"data: {json.dumps(line)}\n\n"
            i = n
            if not j.running and i >= len(j.lines):
                yield f"event: done\ndata: {json.dumps({'code': j.code, 'cancelled': j.cancelled})}\n\n"
                return
            await asyncio.sleep(0.4)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


# ---- Schedule ---------------------------------------------------------
def _sched_view(request: Request, notice: str = "", ok: bool = True):
    return page(request, "_schedule_panel.html", i=scheduler.info(), days=scheduler.DAYS,
                notice=notice, ok=ok, win=scheduler.WIN)


@app.get("/schedule", response_class=HTMLResponse)
def schedule_page(request: Request):
    return page(request, "schedule.html", active="schedule")


@app.get("/schedule/panel", response_class=HTMLResponse)
def schedule_panel(request: Request):
    return _sched_view(request)


@app.get("/schedule/summary", response_class=HTMLResponse)
def schedule_summary(request: Request):
    return page(request, "_schedule_summary.html", i=scheduler.info())


def _sched_action(request: Request, fn, *args):
    try:
        return _sched_view(request, fn(*args))
    except scheduler.ScheduleError as e:
        return _sched_view(request, str(e), ok=False)


@app.post("/schedule/set", response_class=HTMLResponse, dependencies=[Depends(require_token)])
async def schedule_set(request: Request):
    f = await request.form()
    return _sched_action(request, scheduler.install, f.get("day", ""), f.get("time", ""))


@app.post("/schedule/remove", response_class=HTMLResponse, dependencies=[Depends(require_token)])
def schedule_remove(request: Request):
    return _sched_action(request, scheduler.remove)


@app.post("/schedule/run", response_class=HTMLResponse, dependencies=[Depends(require_token)])
def schedule_run(request: Request):
    return _sched_action(request, scheduler.run_now)


# ---- MCP / Connect ----------------------------------------------------
def _connect_view(request: Request, notice: str = "", ok: bool = True, test=None):
    return page(request, "_connect_panel.html", code=mcpreg.code_status(), desktop=mcpreg.desktop_status(),
                add_cmd=mcpreg.code_add_command(), snippet=mcpreg.desktop_snippet(),
                notice=notice, ok=ok, test=test)


@app.get("/connect", response_class=HTMLResponse)
def connect_page(request: Request):
    return page(request, "connect.html", active="connect")


@app.get("/connect/panel", response_class=HTMLResponse)
def connect_panel(request: Request):
    return _connect_view(request)


CONNECT_ACTIONS = {
    "code-register": mcpreg.code_register, "code-remove": mcpreg.code_remove,
    "desktop-register": mcpreg.desktop_register, "desktop-remove": mcpreg.desktop_remove,
}


@app.post("/connect/{action}", response_class=HTMLResponse, dependencies=[Depends(require_token)])
async def connect_action(request: Request, action: str):
    if action == "test":
        return _connect_view(request, test=await mcpreg.test_server())
    fn = CONNECT_ACTIONS.get(action)
    if not fn:
        raise HTTPException(404)
    try:
        msg = await asyncio.to_thread(fn)
        return await asyncio.to_thread(_connect_view, request, msg)
    except mcpreg.RegError as e:
        return await asyncio.to_thread(_connect_view, request, str(e), False)
