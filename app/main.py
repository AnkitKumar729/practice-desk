"""Web process: JSON API under /api and the single-page app for everything else."""
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import auth, chat, db, documents, firms  # noqa: F401  (chat and documents register routes on ws_router)
from .access import ws_router

@asynccontextmanager
async def lifespan(app):
    db.init(size=int(os.getenv("DB_POOL", "8")))
    yield


app = FastAPI(title="Practice Desk API", version="1.0", lifespan=lifespan,
              description="Document intelligence for accounting practices. All /api/ws/{ws} routes are limited "
                          "to one client workspace of one firm.")


@app.middleware("http")
async def same_site_writes(request: Request, call_next):
    """Browsers cannot send this header cross-site without CORS approval, which this API never gives."""
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.url.path.startswith("/api/") \
            and request.headers.get("x-requested-with") != "practice-desk":
        return JSONResponse({"error": {"code": "missing_header", "message": "Send X-Requested-With: practice-desk."}}, 403)
    return await call_next(request)


@app.exception_handler(StarletteHTTPException)
def http_error(request: Request, exc: StarletteHTTPException):
    codes = {400: "bad_request", 401: "not_logged_in", 403: "forbidden", 404: "not_found", 409: "conflict", 429: "too_many"}
    return JSONResponse({"error": {"code": codes.get(exc.status_code, "error"), "message": exc.detail}}, exc.status_code)


@app.exception_handler(RequestValidationError)
def validation_error(request: Request, exc: RequestValidationError):
    first = exc.errors()[0]
    where = ".".join(str(p) for p in first["loc"][1:]) or "request"
    return JSONResponse({"error": {"code": "invalid_input", "message": f"{where}: {first['msg']}"}}, 422)


app.include_router(auth.router)
app.include_router(firms.router)
app.include_router(ws_router)


@app.get("/ping")
def ping():
    return {"ok": True}


@app.get("/ops")
def ops(x_ops_token: str | None = Header(default=None)):
    """Queue and answer signals for operators. Needs the X-Ops-Token header."""
    if not os.getenv("OPS_TOKEN") or x_ops_token != os.getenv("OPS_TOKEN"):
        raise HTTPException(404, "Not found.")
    queue = db.one("""select count(*) filter (where status = 'queued') as queued,
                      count(*) filter (where status = 'processing') as processing,
                      extract(epoch from now() - min(created_at) filter (where status = 'queued'))::int as oldest_queued_seconds,
                      count(*) filter (where status = 'failed' and stage = 'extract' and created_at > now() - interval '1 hour') as failed_extract_1h,
                      count(*) filter (where status = 'failed' and stage = 'index' and created_at > now() - interval '1 hour') as failed_index_1h
                      from documents""")
    answers = db.one("""select count(*) as answers_1h,
                        percentile_cont(0.5) within group (order by (content->>'latency_ms')::int) as p50_ms,
                        percentile_cont(0.95) within group (order by (content->>'latency_ms')::int) as p95_ms,
                        avg(case when (content->'cache'->>'hit')::boolean then 1.0 else 0.0 end) as cache_hit_rate,
                        count(*) filter (where content->>'mode' = 'evidence_only') as evidence_only
                        from messages where role = 'assistant' and created_at > now() - interval '1 hour'""")
    llm = db.one("""select count(*) as n from messages where role = 'assistant' and created_at > now() - interval '1 day'
                    and (content->>'llm_called')::boolean""")
    workers = db.one("select count(*) as n from pg_stat_activity where application_name = 'practice-desk-worker'")
    return {"queue": queue, "answers_last_hour": answers, "llm_calls_24h": llm["n"], "worker_connections": workers["n"]}


WEB = Path(__file__).resolve().parent.parent / "web" / "dist"


@app.get("/{path:path}", include_in_schema=False)
def spa(path: str):
    """Serves the built web app; unknown paths get index.html so client-side routes work on reload."""
    if path.startswith("api/"):
        raise HTTPException(404, "Not found.")
    file = (WEB / path).resolve()
    if path and file.is_file() and WEB in file.parents:
        return FileResponse(file)
    index = WEB / "index.html"
    if not index.exists():
        return JSONResponse({"message": "API is running. Build the web app with `npm run build` in web/."})
    return FileResponse(index, headers={"Cache-Control": "no-cache"})
