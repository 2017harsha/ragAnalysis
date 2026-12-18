"""Session cookie, CSRF check, API-key encryption and log redaction."""
from __future__ import annotations

import logging
import re

import base64
import hashlib

from cryptography.fernet import Fernet
from fastapi import Depends, HTTPException, Request, Response
from itsdangerous import BadSignature, URLSafeTimedSerializer

from .settings import get_settings
from .store import SessionData, store

COOKIE_NAME = "rag_session"
_serializer: URLSafeTimedSerializer | None = None
_fernet: Fernet | None = None


def _get_serializer() -> URLSafeTimedSerializer:
    global _serializer
    if _serializer is None:
        _serializer = URLSafeTimedSerializer(get_settings().secret_key, salt="rag-session")
    return _serializer


def _fernet_key(raw: str) -> bytes:
    """Use a real Fernet key as is; derive one from any other secret string
    (for example a value a hosting platform generated); generate one when empty."""
    if not raw:
        return Fernet.generate_key()
    try:
        Fernet(raw.encode())
        return raw.encode()
    except (ValueError, TypeError):
        return base64.urlsafe_b64encode(hashlib.sha256(raw.encode()).digest())


def fernet() -> Fernet:
    global _fernet
    if _fernet is None:
        _fernet = Fernet(_fernet_key(get_settings().encryption_key))
    return _fernet


def set_session_cookie(response: Response, sid: str) -> None:
    s = get_settings()
    token = _get_serializer().dumps({"sid": sid})
    response.set_cookie(
        COOKIE_NAME, token, max_age=s.session_max_hours * 3600, httponly=True,
        secure=s.cookie_secure, samesite="lax", path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(COOKIE_NAME, path="/")


def read_sid(request: Request) -> str | None:
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        return None
    try:
        data = _get_serializer().loads(token, max_age=get_settings().session_max_hours * 3600)
    except BadSignature:
        return None
    return data.get("sid")


def get_session(request: Request) -> SessionData:
    sid = read_sid(request)
    session = store.get(sid) if sid else None
    if session is None:
        raise HTTPException(status_code=401, detail={"code": "session_ended",
                                                     "message": "Your session ended. Please start again."})
    return session


def csrf_check(request: Request) -> None:
    """Writes must carry X-Requested-With. Browsers cannot add it cross-site
    without a CORS preflight, which only the frontend origin passes."""
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        if request.headers.get("x-requested-with") != "rag-lab":
            raise HTTPException(status_code=403, detail={"code": "csrf", "message": "Missing request header."})


SessionDep = Depends(get_session)


# --- Log redaction ---------------------------------------------------------
_KEY_PATTERNS = [
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"sk-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"AIza[0-9A-Za-z_\-]{20,}"),
    re.compile(r"(?i)(x-api-key|authorization)[\"']?\s*[:=]\s*[\"']?[^\s\"',}]+"),
]


def redact(text: str) -> str:
    for pattern in _KEY_PATTERNS:
        text = pattern.sub("[REDACTED]", text)
    return text


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # Format first, then redact the finished text: converting args to str
        # would break numeric placeholders such as %d.
        try:
            message = record.getMessage()
        except Exception:  # malformed record: redact what we have
            message = str(record.msg)
        record.msg = redact(message)
        record.args = None
        return True


def install_log_redaction() -> None:
    f = RedactingFilter()
    for name in ("", "uvicorn", "uvicorn.access", "uvicorn.error", "httpx", "httpcore"):
        logging.getLogger(name).addFilter(f)
    # httpx logs full request lines; keep it quiet.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
