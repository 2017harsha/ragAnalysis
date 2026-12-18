"""FastAPI entry point: `uvicorn app.main:app --reload --port 8000`."""
from __future__ import annotations

import asyncio
import contextlib
import logging
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from .api import router
from .security import install_log_redaction
from .settings import get_settings
from .store import store

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
install_log_redaction()


async def _sweeper() -> None:
    while True:
        await asyncio.sleep(60)
        ended = store.sweep()
        if ended:
            logging.getLogger("rag").info("ended %d expired session(s)", ended)


@contextlib.asynccontextmanager
async def lifespan(_app: FastAPI):
    task = asyncio.create_task(_sweeper())
    yield
    task.cancel()


app = FastAPI(title="RAG Parameter Lab API", version="0.1.0-prototype", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in get_settings().cors_origins.split(",") if o.strip()],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("X-Frame-Options", "DENY")
    if get_settings().cookie_secure:
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    return response


@app.exception_handler(HTTPException)
async def http_error(_req: Request, exc: HTTPException):
    detail = exc.detail if isinstance(exc.detail, dict) else {"code": "error", "message": str(exc.detail)}
    return JSONResponse(status_code=exc.status_code, content={"error": detail})


@app.exception_handler(RequestValidationError)
async def validation_error(_req: Request, exc: RequestValidationError):
    err = exc.errors()[0]
    field = ".".join(str(x) for x in err.get("loc", [])[1:]) or "body"
    return JSONResponse(status_code=422, content={"error": {"code": "invalid_value", "field": field,
                                                            "message": f"{field}: {err['msg']}"}})


@app.get("/health")
def health():
    return {"ok": True, "sessions": store.count()}


app.include_router(router, prefix="/api")


# Single-service hosting (e.g. Render): serve the built frontend from this process.
_static = get_settings().static_dir
if _static and Path(_static, "index.html").is_file():
    _root = Path(_static).resolve()

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        if path == "api" or path.startswith("api/"):
            raise HTTPException(404, {"code": "not_found", "message": "Not found."})
        target = (_root / path).resolve()
        if path and target.is_file() and _root in target.parents:
            cache = "public, max-age=31536000, immutable" if path.startswith("assets/") else "no-cache"
            return FileResponse(target, headers={"Cache-Control": cache})
        return FileResponse(_root / "index.html", headers={"Cache-Control": "no-cache"})
