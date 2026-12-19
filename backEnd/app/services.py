"""Shared helpers used by several routes."""
from __future__ import annotations

import asyncio
import json
import logging

from fastapi import HTTPException

from .ingest import chunk_pages, embed_texts
from .providers import ProviderError, catalog, company_key, get_provider, model_info
from .security import fernet
from .store import Document, SessionData

log = logging.getLogger("rag.audit")


def audit(session: SessionData, action: str, **fields) -> None:
    """Audit event: hashed email, action, time. No content and no keys."""
    import hashlib

    who = hashlib.sha256(session.email.lower().encode()).hexdigest()[:16]
    log.info(json.dumps({"audit": action, "user": who, **fields}))


def key_for(session: SessionData, provider: str) -> str | None:
    entry = session.keys.get(provider)
    if entry:
        return fernet().decrypt(entry["token"]).decode()
    return company_key(provider) or None


def key_source(session: SessionData, provider: str) -> str | None:
    if provider in session.keys:
        return "session"
    if company_key(provider):
        return "company"
    return None


MODEL_CACHE_SECONDS = 600


def _merge_with_catalog(provider: str, live: list[dict]) -> list[dict]:
    """Live models, with price and limits from providers.yaml where it knows the model.
    Models listed in providers.yaml come first, in that order."""
    known = {m["id"]: i for i, m in enumerate(catalog()["providers"][provider]["models"])}
    out = []
    for m in live:
        info = model_info(provider, m["id"]) or {}
        out.append({"id": m["id"], "label": info.get("label") or m.get("label") or m["id"],
                    "context_window": info.get("context_window") or m.get("context_window") or 100000,
                    "max_output_tokens": info.get("max_output_tokens") or min(m.get("max_output_tokens") or 4096, 4096),
                    "price_in": info.get("price_in"), "price_out": info.get("price_out")})
    return sorted(out, key=lambda m: (known.get(m["id"], len(known)), m["label"].lower()))


async def live_models(session: SessionData, provider: str, key: str | None = None,
                      refresh: bool = False) -> list[dict] | None:
    """Models the provider says this key can use now (cached 10 minutes per session).
    None when the provider has no models API. Raises ProviderError."""
    import time

    cached = session.model_cache.get(provider)
    if cached and not refresh and key is None and time.time() - cached["at"] < MODEL_CACHE_SECONDS:
        return cached["models"]
    live = await get_provider(provider, key if key is not None else key_for(session, provider)).list_models()
    if live is None:
        return None
    models = _merge_with_catalog(provider, live)
    session.model_cache[provider] = {"at": time.time(), "models": models}
    return models


def session_model_info(session: SessionData, provider: str, model: str) -> dict | None:
    """Model details from the live list fetched for this session, else providers.yaml."""
    for m in (session.model_cache.get(provider) or {}).get("models", []):
        if m["id"] == model:
            return m
    return model_info(provider, model)


def api_error(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message, **extra})


def provider_http_error(e: ProviderError) -> HTTPException:
    status = {"invalid_key": 400, "no_key": 412, "rate_limited": 429, "timeout": 504,
              "model_not_found": 400, "context_too_long": 400}.get(e.code, 502)
    return api_error(status, e.code, e.message, retry_after=e.retry_after)


async def index_document(session: SessionData, doc: Document) -> None:
    """Chunk and embed the stored page text with the session's current config."""
    cfg = session.config
    try:
        doc.status, doc.progress = "chunking", 0.4
        await asyncio.sleep(0)
        chunks = chunk_pages(doc.pages, cfg.chunk_size, cfg.chunk_overlap)
        if not chunks:
            doc.chunks, doc.vectors = [], None
            doc.status, doc.progress = "ready", 1.0
            doc.index_signature = cfg.index_signature()
            return
        doc.status, doc.progress = "embedding", 0.6
        vectors = await embed_texts(cfg.embedding_model, [c.text for c in chunks],
                                    lambda p: key_for(session, p))
        # Swap in the new index in one step, so chat keeps the old one until now.
        doc.chunks, doc.vectors = chunks, vectors
        doc.index_signature = cfg.index_signature()
        doc.index_version += 1
        doc.summary, doc.starter_questions = None, []
        doc.status, doc.progress, doc.error = "ready", 1.0, None
    except ProviderError as e:
        doc.status, doc.error = "failed", e.message
    except Exception as e:  # noqa: BLE001
        logging.getLogger("rag").exception("indexing failed")
        doc.status, doc.error = "failed", f"Indexing failed: {type(e).__name__}"


def spawn(session: SessionData, coro) -> asyncio.Task:
    task = asyncio.create_task(coro)
    session.tasks.add(task)
    task.add_done_callback(session.tasks.discard)
    return task


async def complete_text(session: SessionData, system: str, user: str, max_tokens: int,
                        context_chunks: list[dict] | None = None) -> str:
    """Non-streaming helper for summaries and starter questions."""
    from .providers import ChatParams

    cfg = session.config
    key = key_for(session, cfg.provider)
    prov = get_provider(cfg.provider, key)
    params = ChatParams(model=cfg.model, temperature=0.2, top_p=1.0, top_k=cfg.top_k, max_tokens=max_tokens,
                        system=system, messages=[{"role": "user", "content": user}],
                        context_chunks=context_chunks or [])
    out = []
    async for d in prov.chat(params):
        out.append(d.text)
    return "".join(out)


def parse_json(text: str):
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text[text.find("\n") + 1:] if "\n" in text else text
    start = min([i for i in (text.find("{"), text.find("[")) if i >= 0], default=-1)
    if start < 0:
        raise ValueError("no JSON found")
    end = max(text.rfind("}"), text.rfind("]"))
    return json.loads(text[start:end + 1])
