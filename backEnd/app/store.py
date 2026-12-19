"""In-memory, session-scoped store.

Everything a user provides lives in a SessionData object and nowhere else.
A session ends on logout, after the idle timeout, or at the absolute limit,
and its object is dropped. Nothing is written to disk.

The prototype keeps sessions in this process. Going live, swap this module
for a Redis implementation with persistence turned off (see the Technical PRD).
"""
from __future__ import annotations

import asyncio
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from .rag_config import RagConfig
from .settings import get_settings


@dataclass
class Chunk:
    index: int
    text: str
    page: int


@dataclass
class Document:
    id: str
    filename: str
    mime: str
    size_bytes: int
    status: str = "uploading"  # uploading, extracting, chunking, embedding, ready, failed
    progress: float = 0.0
    error: str | None = None
    warning: str | None = None
    pages: list[str] = field(default_factory=list)  # extracted text per page
    word_count: int = 0
    chunks: list[Chunk] = field(default_factory=list)
    vectors: np.ndarray | None = None
    index_signature: tuple | None = None
    index_version: int = 0
    starter_questions: list[str] = field(default_factory=list)
    summary: dict | None = None
    summary_version: int = -1
    created_at: float = field(default_factory=time.time)

    def meta(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "filename": self.filename,
            "size_bytes": self.size_bytes,
            "status": self.status,
            "progress": round(self.progress, 2),
            "error": self.error,
            "warning": self.warning,
            "pages": len(self.pages),
            "word_count": self.word_count,
            "chunk_count": len(self.chunks) if self.status == "ready" else None,
            "index_version": self.index_version,
            "created_at": self.created_at,
        }


@dataclass
class Message:
    id: str
    role: str  # user or assistant
    content: str
    created_at: float = field(default_factory=time.time)
    sources: list[dict] = field(default_factory=list)
    model: str | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    latency_ms: int | None = None
    cost_estimate: float | None = None
    memory_turns_sent: int | None = None
    config_version: int | None = None
    rating: str | None = None
    rating_comment: str | None = None
    stopped: bool = False

    def public(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items()}


@dataclass
class Report:
    id: str
    status: str = "generating"
    error: str | None = None
    pdf: bytes | None = None
    filename: str = "report.pdf"
    expires_at: float = 0.0


@dataclass
class SessionData:
    sid: str
    username: str
    email: str
    started_at: float
    last_seen: float
    configs: list[RagConfig] = field(default_factory=lambda: [RagConfig()])
    keys: dict[str, dict] = field(default_factory=dict)  # provider -> {token, last4}
    # provider -> {"at": epoch seconds, "models": [...]}: live model lists from each provider
    model_cache: dict[str, dict] = field(default_factory=dict)
    documents: dict[str, Document] = field(default_factory=dict)
    active_document_id: str | None = None
    chats: dict[str, list[Message]] = field(default_factory=dict)  # doc id -> messages
    reports: dict[str, Report] = field(default_factory=dict)
    tasks: set[asyncio.Task] = field(default_factory=set)

    @property
    def config(self) -> RagConfig:
        return self.configs[-1]

    @property
    def config_version(self) -> int:
        return len(self.configs)


class SessionStore:
    def __init__(self) -> None:
        self._sessions: dict[str, SessionData] = {}
        self._lock = threading.Lock()

    def create(self, username: str, email: str) -> SessionData:
        now = time.time()
        sid = secrets.token_urlsafe(24)
        data = SessionData(sid=sid, username=username, email=email, started_at=now, last_seen=now)
        with self._lock:
            self._sessions[sid] = data
        return data

    def get(self, sid: str) -> SessionData | None:
        s = get_settings()
        now = time.time()
        with self._lock:
            data = self._sessions.get(sid)
            if data is None:
                return None
            idle = now - data.last_seen > s.session_idle_minutes * 60
            too_old = now - data.started_at > s.session_max_hours * 3600
            if idle or too_old:
                self._drop(sid)
                return None
            data.last_seen = now
            return data

    def end(self, sid: str) -> None:
        with self._lock:
            self._drop(sid)

    def sweep(self) -> int:
        """Remove expired sessions and reports. Returns the number of sessions ended."""
        s = get_settings()
        now = time.time()
        ended = 0
        with self._lock:
            for sid, data in list(self._sessions.items()):
                if (now - data.last_seen > s.session_idle_minutes * 60
                        or now - data.started_at > s.session_max_hours * 3600):
                    self._drop(sid)
                    ended += 1
                    continue
                for rid, rep in list(data.reports.items()):
                    if rep.expires_at and now > rep.expires_at:
                        del data.reports[rid]
        return ended

    def count(self) -> int:
        return len(self._sessions)

    def _drop(self, sid: str) -> None:
        data = self._sessions.pop(sid, None)
        if data is None:
            return
        for task in data.tasks:
            task.cancel()
        # Clear references so nothing user-provided lingers on the object.
        data.keys.clear()
        data.documents.clear()
        data.chats.clear()
        data.reports.clear()


store = SessionStore()


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(6)}"
