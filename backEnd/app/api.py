"""HTTP API. Every /session route works only on the caller's own session."""
from __future__ import annotations

import asyncio
import json
import re
import time
from datetime import datetime, timezone
from urllib.parse import unquote

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, ValidationError

from . import report_pdf
from .ingest import IngestError, embed_texts, extract, retrieve, sniff
from .providers import (ChatParams, ProviderError, catalog, estimate_cost, estimate_tokens, get_provider)
from .rag_config import DEFAULT_SYSTEM_PROMPT, RagConfig
from .security import clear_session_cookie, csrf_check, fernet, get_session, read_sid, set_session_cookie
from .services import (api_error, audit, complete_text, index_document, key_for, key_source, live_models,
                       parse_json, provider_http_error, session_model_info, spawn)
from .settings import get_settings
from .store import Document, Message, Report, SessionData, new_id, store

router = APIRouter(dependencies=[Depends(csrf_check)])
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


# --- Step 1: start a session (prototype: no OTP) ---------------------------
class StartBody(BaseModel):
    username: str = Field(min_length=2, max_length=40)
    email: str = Field(min_length=3, max_length=254)


def _me(s: SessionData) -> dict:
    st = get_settings()
    return {
        "username": s.username, "email": s.email, "verified": False,
        "started_at": s.started_at,
        "expires_at": min(s.started_at + st.session_max_hours * 3600, s.last_seen + st.session_idle_minutes * 60),
        "idle_minutes": st.session_idle_minutes,
    }


@router.post("/session/start")
def start_session(body: StartBody, request: Request, response: Response):
    email = body.email.strip()
    if not EMAIL_RE.match(email):
        raise api_error(422, "invalid_email", "Enter a valid email address.")
    old = read_sid(request)
    if old:
        store.end(old)
    s = store.create(body.username.strip(), email)
    set_session_cookie(response, s.sid)
    audit(s, "session_start")
    return _me(s)


@router.get("/auth/me")
def me(s: SessionData = Depends(get_session)):
    return _me(s)


@router.post("/auth/logout")
def logout(request: Request, response: Response):
    sid = read_sid(request)
    if sid:
        s = store.get(sid)
        if s:
            audit(s, "session_end")
        store.end(sid)
    clear_session_cookie(response)
    return {"ended": True}


# --- Step 2: documents -----------------------------------------------------
@router.post("/session/documents", status_code=202)
async def upload_document(request: Request, s: SessionData = Depends(get_session)):
    st = get_settings()
    filename = unquote(request.headers.get("x-filename", "")).strip() or "document"
    filename = re.sub(r"[\\/\x00-\x1f]", "_", filename)[:200]
    if len(s.documents) >= st.max_documents_per_session:
        raise api_error(409, "too_many_documents",
                        f"A session holds at most {st.max_documents_per_session} documents. Remove one first.")
    limit = st.max_upload_mb * 1024 * 1024
    declared = int(request.headers.get("content-length") or 0)
    if declared > limit:
        raise api_error(413, "too_large", f"Files must be {st.max_upload_mb} MB or smaller.")
    # Read the raw body into memory. No multipart parsing, so no temp files.
    buf = bytearray()
    async for part in request.stream():
        buf.extend(part)
        if len(buf) > limit:
            raise api_error(413, "too_large", f"Files must be {st.max_upload_mb} MB or smaller.")
    data = bytes(buf)
    if not data:
        raise api_error(400, "empty", "The file is empty.")
    try:
        kind = sniff(filename, data)
    except IngestError as e:
        raise api_error(e.status, e.code, e.message)

    doc = Document(id=new_id("doc"), filename=filename, mime=kind, size_bytes=len(data))
    s.documents[doc.id] = doc
    s.chats.setdefault(doc.id, [])
    if s.active_document_id is None:
        s.active_document_id = doc.id
    audit(s, "document_upload", doc=doc.id, size=len(data))

    async def run():
        nonlocal data
        try:
            doc.status, doc.progress = "extracting", 0.2
            doc.pages = await asyncio.to_thread(extract, kind, data)
        except Exception:  # noqa: BLE001
            doc.status, doc.error = "failed", "Could not read text from this file."
            return
        finally:
            data = b""  # release the original bytes
        doc.word_count = sum(len(p.split()) for p in doc.pages)
        if doc.word_count < 20 * max(1, len(doc.pages)) and kind == "pdf" and doc.word_count < 50:
            doc.warning = "No text found. This looks like a scanned PDF; OCR is not supported yet."
        await index_document(s, doc)

    spawn(s, run())
    return doc.meta()


@router.get("/session/documents")
def list_documents(s: SessionData = Depends(get_session)):
    return {"active_document_id": s.active_document_id,
            "documents": [d.meta() for d in s.documents.values()]}


def _doc(s: SessionData, doc_id: str) -> Document:
    doc = s.documents.get(doc_id)
    if doc is None:
        raise api_error(404, "not_found", "Document not found.")
    return doc


@router.get("/session/documents/{doc_id}")
def get_document(doc_id: str, s: SessionData = Depends(get_session)):
    return _doc(s, doc_id).meta()


@router.post("/session/documents/{doc_id}/activate")
def activate_document(doc_id: str, s: SessionData = Depends(get_session)):
    _doc(s, doc_id)
    s.active_document_id = doc_id
    return {"active_document_id": doc_id}


@router.delete("/session/documents/{doc_id}")
def delete_document(doc_id: str, s: SessionData = Depends(get_session)):
    _doc(s, doc_id)
    del s.documents[doc_id]
    s.chats.pop(doc_id, None)
    if s.active_document_id == doc_id:
        s.active_document_id = next(iter(s.documents), None)
    audit(s, "document_delete", doc=doc_id)
    return {"deleted": doc_id, "active_document_id": s.active_document_id}


@router.post("/session/documents/{doc_id}/retry", status_code=202)
async def retry_document(doc_id: str, s: SessionData = Depends(get_session)):
    doc = _doc(s, doc_id)
    if not doc.pages:
        raise api_error(409, "needs_upload", "Upload the file again; its text was not extracted.")
    spawn(s, index_document(s, doc))
    return doc.meta()


@router.get("/session/documents/{doc_id}/starters")
async def starter_questions(doc_id: str, s: SessionData = Depends(get_session)):
    doc = _doc(s, doc_id)
    if doc.status != "ready" or not doc.chunks:
        return {"questions": []}
    if doc.starter_questions:
        return {"questions": doc.starter_questions}
    cfg = s.config
    if (catalog()["providers"].get(cfg.provider) or {}).get("needs_key") and not key_for(s, cfg.provider):
        return {"questions": []}
    ctx = [{"text": c.text, "page": c.page} for c in doc.chunks[:5]]
    prompt = ("Here are the first passages of a document:\n\n" + "\n\n".join(c["text"] for c in ctx) +
              "\n\nWrite exactly 3 short questions a reader could ask that this document answers. "
              "Reply with a JSON array of 3 strings and nothing else.")
    try:
        text = await complete_text(s, "STARTERS: You write starter questions.", prompt, 300, ctx)
        qs = [str(q) for q in parse_json(text)][:3]
    except (ProviderError, ValueError):
        qs = []
    doc.starter_questions = qs
    return {"questions": qs}


# --- Step 3: RAG parameters ------------------------------------------------
def _config_payload(s: SessionData, reindexing: bool = False) -> dict:
    return {"config": s.config.model_dump(), "version": s.config_version,
            "defaults": RagConfig().model_dump(), "reindexing": reindexing,
            "unsupported": _unsupported(s.config.provider)}


def _unsupported(provider: str) -> list[str]:
    caps = set((catalog()["providers"].get(provider) or {}).get("capabilities", []))
    return [p for p in ("temperature", "top_p", "top_k") if p not in caps]


@router.get("/session/config")
def get_config(s: SessionData = Depends(get_session)):
    return _config_payload(s)


def _apply_config(s: SessionData, new: RagConfig) -> dict:
    cat = catalog()
    if new.provider not in cat["providers"]:
        raise api_error(422, "invalid_provider", f"Unknown provider: {new.provider}")
    info = session_model_info(s, new.provider, new.model)
    if not info:
        raise api_error(422, "invalid_model", f"{new.model} is not an available {new.provider} model.")
    if new.embedding_model not in {e["id"] for e in cat["embeddings"]}:
        raise api_error(422, "invalid_embedding_model", f"Unknown embedding model: {new.embedding_model}")
    if new.max_tokens > info.get("max_output_tokens", 4096):
        new = new.model_copy(update={"max_tokens": info["max_output_tokens"]})
    old = s.config
    if new == old:
        return _config_payload(s)
    s.configs.append(new)
    reindex = new.index_signature() != old.index_signature()
    if reindex:
        for doc in s.documents.values():
            if doc.pages and doc.status in ("ready", "failed"):
                spawn(s, index_document(s, doc))
    audit(s, "config_change", version=s.config_version, reindex=reindex)
    return _config_payload(s, reindexing=reindex)


@router.put("/session/config")
async def put_config(body: dict, s: SessionData = Depends(get_session)):
    merged = {**s.config.model_dump(), **{k: v for k, v in body.items() if k in RagConfig.model_fields}}
    try:
        new = RagConfig(**merged)
    except ValidationError as e:
        err = e.errors()[0]
        field_name = ".".join(str(x) for x in err.get("loc", [])) or "config"
        raise api_error(422, "invalid_value", f"{field_name}: {err['msg']}", field=field_name)
    return _apply_config(s, new)


@router.post("/session/config/reset")
async def reset_config(s: SessionData = Depends(get_session)):
    keep = {"provider": s.config.provider, "model": s.config.model}
    return _apply_config(s, RagConfig(**keep))


# --- Step 4: providers and session keys ------------------------------------
@router.get("/providers")
def providers():
    cat = catalog()
    out = []
    for pid, p in cat["providers"].items():
        out.append({"id": pid, "label": p["label"], "description": p.get("description", ""),
                    "needs_key": p.get("needs_key", True), "capabilities": p.get("capabilities", []),
                    "models": [{"id": m["id"], "label": m.get("label", m["id"]),
                                "max_output_tokens": m.get("max_output_tokens", 4096),
                                "priced": m.get("price_in") is not None} for m in p["models"]]})
    return {"providers": out, "embeddings": cat["embeddings"], "default_system_prompt": DEFAULT_SYSTEM_PROMPT}


@router.get("/session/keys")
def list_keys(s: SessionData = Depends(get_session)):
    out = {}
    for pid in catalog()["providers"]:
        src = key_source(s, pid)
        if src:
            out[pid] = {"last4": s.keys[pid]["last4"] if src == "session" else None, "source": src}
    return {"keys": out}


class KeyBody(BaseModel):
    key: str = Field(min_length=8, max_length=400)


@router.put("/session/keys/{provider}")
async def put_key(provider: str, body: KeyBody, s: SessionData = Depends(get_session)):
    pinfo = catalog()["providers"].get(provider)
    if not pinfo or not pinfo.get("needs_key"):
        raise api_error(400, "no_key_needed", "This provider does not use an API key.")
    key = body.key.strip()
    started = time.perf_counter()
    try:
        # Listing models checks the key without depending on any one model existing.
        models = await live_models(s, provider, key=key)
        if models is None:
            await get_provider(provider, key).test(pinfo["models"][0]["id"])
    except ProviderError as e:
        raise provider_http_error(e)
    s.keys[provider] = {"token": fernet().encrypt(key.encode()), "last4": key[-4:]}
    audit(s, "key_set", provider=provider)
    return {"provider": provider, "last4": key[-4:], "source": "session", "model_count": len(models or []),
            "latency_ms": int((time.perf_counter() - started) * 1000)}


@router.get("/session/providers/{provider}/models")
async def provider_models(provider: str, refresh: bool = False, s: SessionData = Depends(get_session)):
    """Models for the dropdown: the provider's live list when we can fetch it,
    otherwise the default list from providers.yaml."""
    pinfo = catalog()["providers"].get(provider)
    if not pinfo:
        raise api_error(404, "not_found", "Unknown provider.")
    defaults = [{"id": m["id"], "label": m.get("label", m["id"]), "context_window": m.get("context_window"),
                 "max_output_tokens": m.get("max_output_tokens", 4096), "price_in": m.get("price_in"),
                 "price_out": m.get("price_out")} for m in pinfo["models"]]
    if pinfo.get("needs_key") and not key_for(s, provider):
        return {"source": "default", "reason": "no_key", "models": defaults}
    try:
        models = await live_models(s, provider, refresh=refresh)
    except ProviderError as e:
        return {"source": "default", "reason": e.code, "message": e.message, "models": defaults}
    if models is None:
        return {"source": "default", "reason": "no_models_api", "models": defaults}
    return {"source": "live", "checked_at": int(s.model_cache[provider]["at"]), "models": models}


@router.delete("/session/keys/{provider}")
def delete_key(provider: str, s: SessionData = Depends(get_session)):
    s.keys.pop(provider, None)
    s.model_cache.pop(provider, None)
    audit(s, "key_delete", provider=provider)
    return {"deleted": provider}


@router.post("/session/keys/{provider}/test")
async def test_key(provider: str, s: SessionData = Depends(get_session)):
    pinfo = catalog()["providers"].get(provider)
    if not pinfo:
        raise api_error(404, "not_found", "Unknown provider.")
    key = key_for(s, provider)
    if pinfo.get("needs_key") and not key:
        raise api_error(412, "no_key", "Add a key first.")
    model = s.config.model if s.config.provider == provider else pinfo["models"][0]["id"]
    started = time.perf_counter()
    try:
        await get_provider(provider, key).test(model)
    except ProviderError as e:
        raise provider_http_error(e)
    return {"ok": True, "latency_ms": int((time.perf_counter() - started) * 1000),
            "last4": (s.keys.get(provider) or {}).get("last4")}


# --- Step 5: chat ----------------------------------------------------------
@router.get("/session/chat/{doc_id}")
def get_chat(doc_id: str, s: SessionData = Depends(get_session)):
    _doc(s, doc_id)
    return {"messages": [m.public() for m in s.chats.get(doc_id, [])]}


@router.delete("/session/chat/{doc_id}")
def clear_chat(doc_id: str, s: SessionData = Depends(get_session)):
    _doc(s, doc_id)
    s.chats[doc_id] = []
    return {"cleared": doc_id}


class AskBody(BaseModel):
    document_id: str
    question: str = Field(min_length=1, max_length=4000)


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def _memory_pairs(history: list[Message]) -> list[tuple[Message, Message]]:
    pairs, pending = [], None
    for m in history:
        if m.role == "user":
            pending = m
        elif m.role == "assistant" and pending is not None:
            pairs.append((pending, m))
            pending = None
    return pairs


@router.post("/session/chat/messages")
async def ask(body: AskBody, request: Request, s: SessionData = Depends(get_session)):
    doc = _doc(s, body.document_id)
    if doc.status != "ready":
        raise api_error(409, "not_ready", "The document is still being indexed.")
    if not doc.chunks:
        raise api_error(409, "no_text", "This document has no text to search.")
    cfg = s.config
    cfg_version = s.config_version
    pinfo = catalog()["providers"][cfg.provider]
    key = key_for(s, cfg.provider)
    if pinfo.get("needs_key") and not key:
        raise api_error(412, "no_key", f"Add a {pinfo['label']} key in step 3 before chatting.")
    history = s.chats.setdefault(doc.id, [])
    if len(history) >= get_settings().max_messages_per_document:
        raise api_error(409, "chat_full", "This chat is full. Clear it to continue.")

    question = body.question.strip()
    user_msg = Message(id=new_id("msg"), role="user", content=question, config_version=cfg_version)
    prior = list(history)
    history.append(user_msg)

    async def stream():
        started = time.perf_counter()
        answer = Message(id=new_id("msg"), role="assistant", content="", model=cfg.model,
                         config_version=cfg_version)
        try:
            emb_model = doc.index_signature[2] if doc.index_signature else cfg.embedding_model
            qvec = (await embed_texts(emb_model, [question], lambda p: key_for(s, p)))[0]
            sources = retrieve(doc, qvec, cfg.top_k, cfg.similarity_threshold, cfg.search_type)
            yield _sse("sources", {"user_message_id": user_msg.id, "message_id": answer.id, "sources": [
                {**src, "tag": f"S{i + 1}"} for i, src in enumerate(sources)]})

            # Memory: the last N complete Q&A pairs, trimmed to fit the context window.
            pairs = _memory_pairs(prior)[-cfg.memory_window:] if cfg.memory_window else []
            ctx_text = "\n\n".join(f"[S{i + 1} p.{src['page']}] {src['text']}" for i, src in enumerate(sources))
            budget = int((session_model_info(s, cfg.provider, cfg.model) or {}).get("context_window", 100000) * 0.8)
            fixed = estimate_tokens(cfg.system_prompt + ctx_text + question) + cfg.max_tokens
            while pairs and fixed + sum(estimate_tokens(q.content + a.content) for q, a in pairs) > budget:
                pairs = pairs[1:]
            messages = []
            for q, a in pairs:
                messages += [{"role": "user", "content": q.content}, {"role": "assistant", "content": a.content}]
            final = (f"Document context:\n{ctx_text}\n\nQuestion: {question}" if sources else
                     f"Document context: (no passage passed the relevance threshold)\n\nQuestion: {question}")
            messages.append({"role": "user", "content": final})
            answer.memory_turns_sent = len(pairs)

            params = ChatParams(model=cfg.model, temperature=cfg.temperature, top_p=cfg.top_p, top_k=cfg.top_k,
                                max_tokens=cfg.max_tokens, system=cfg.system_prompt, messages=messages,
                                context_chunks=sources)
            provider = get_provider(cfg.provider, key)
            parts: list[str] = []
            first_token_ms = None
            async for d in provider.chat(params):
                if d.text:
                    if first_token_ms is None:
                        first_token_ms = int((time.perf_counter() - started) * 1000)
                    parts.append(d.text)
                    yield _sse("token", {"text": d.text})
                    if await request.is_disconnected():
                        answer.stopped = True
                        break
                if d.tokens_in is not None:
                    answer.tokens_in = d.tokens_in
                if d.tokens_out is not None:
                    answer.tokens_out = d.tokens_out
            answer.content = "".join(parts)
            answer.sources = sources
            answer.latency_ms = int((time.perf_counter() - started) * 1000)
            answer.tokens_in = answer.tokens_in or estimate_tokens(
                cfg.system_prompt + "".join(m["content"] for m in messages))
            answer.tokens_out = answer.tokens_out or estimate_tokens(answer.content)
            answer.cost_estimate = estimate_cost(cfg.provider, cfg.model, answer.tokens_in, answer.tokens_out)
            history.append(answer)
            yield _sse("done", {**answer.public(), "first_token_ms": first_token_ms})
        except ProviderError as e:
            # Keep the question; drop it only if nothing was answered, so retry is clean.
            if user_msg in history:
                history.remove(user_msg)
            yield _sse("error", {"code": e.code, "message": e.message, "retry_after": e.retry_after})
        except asyncio.CancelledError:
            answer.stopped = True
            answer.content = answer.content or ""
            raise

    audit(s, "chat_question", doc=doc.id, config_version=cfg_version)
    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


class RatingBody(BaseModel):
    rating: str | None = Field(None, pattern="^(up|down)$")
    comment: str | None = Field(None, max_length=1000)


@router.patch("/session/messages/{msg_id}/rating")
def rate(msg_id: str, body: RatingBody, s: SessionData = Depends(get_session)):
    for msgs in s.chats.values():
        for m in msgs:
            if m.id == msg_id and m.role == "assistant":
                m.rating = body.rating
                m.rating_comment = body.comment
                return m.public()
    raise api_error(404, "not_found", "Message not found.")


# --- Step 6: report --------------------------------------------------------
class ReportBody(BaseModel):
    document_id: str
    message_ids: list[str] | None = None
    recommendation: str = Field("", max_length=1000)


async def _summary(s: SessionData, doc: Document) -> dict:
    if doc.summary and doc.summary_version == doc.index_version:
        return doc.summary
    cfg = s.config
    ask_json = ("Reply with JSON only: {\"summary\": \"150 to 300 words\", \"key_topics\": [up to 6 strings], "
                "\"entities\": [up to 6 notable names]}.")
    system = "SUMMARY: You summarise documents accurately and only from the text given."
    window = (session_model_info(s, cfg.provider, cfg.model) or {}).get("context_window", 100000)
    chunks = doc.chunks
    total = sum(estimate_tokens(c.text) for c in chunks)
    ctx = [{"text": c.text, "page": c.page} for c in chunks[:40]]
    if cfg.provider == "demo" or total < window * 0.6:
        text = "\n\n".join(c.text for c in chunks)
        out = await complete_text(s, system, f"Document:\n{text}\n\n{ask_json}", 1200, ctx)
    else:
        groups = [chunks[i:i + 8] for i in range(0, len(chunks), 8)]
        sem = asyncio.Semaphore(4)

        async def part(g):
            async with sem:
                return await complete_text(s, "You summarise passages briefly and accurately.",
                                           "Summarise these passages in under 120 words:\n\n" +
                                           "\n\n".join(c.text for c in g), 400)

        partials = await asyncio.gather(*(part(g) for g in groups))
        out = await complete_text(s, system, "Partial summaries of one document:\n\n" + "\n\n".join(partials) +
                                  "\n\n" + ask_json, 1200)
    try:
        data = parse_json(out)
        result = {"summary": str(data.get("summary", "")), "key_topics": [str(x) for x in data.get("key_topics", [])][:6],
                  "entities": [str(x) for x in data.get("entities", [])][:6]}
    except (ValueError, AttributeError):
        result = {"summary": out.strip()[:2500], "key_topics": [], "entities": []}
    doc.summary, doc.summary_version = result, doc.index_version
    return result


def _config_rows(cfg: RagConfig, provider_label: str, emb_label: str) -> list[tuple[str, str]]:
    return [
        ("Provider / model", f"{provider_label} · {cfg.model}"),
        ("Embedding model", emb_label),
        ("Temperature", f"{cfg.temperature:g}"),
        ("Top-p", f"{cfg.top_p:g}"),
        ("Top-k chunks", str(cfg.top_k)),
        ("Chunk size / overlap (tokens)", f"{cfg.chunk_size} / {cfg.chunk_overlap}"),
        ("Similarity threshold", "0 (off)" if cfg.similarity_threshold == 0 else f"{cfg.similarity_threshold:g}"),
        ("Search type", "MMR" if cfg.search_type == "mmr" else "Similarity"),
        ("Max output tokens", str(cfg.max_tokens)),
        ("Memory window", f"{cfg.memory_window} turns"),
        ("System prompt", cfg.system_prompt),
    ]


async def _build_report(s: SessionData, rep: Report, body: ReportBody) -> None:
    try:
        doc = _doc(s, body.document_id)
        msgs = s.chats.get(doc.id, [])
        pairs = _memory_pairs(msgs)
        if body.message_ids is not None:
            wanted = set(body.message_ids)
            pairs = [(q, a) for q, a in pairs if a.id in wanted or q.id in wanted]
        summary = await _summary(s, doc)
        used_versions = sorted({a.config_version for _, a in pairs if a.config_version}) or [s.config_version]
        cfg = s.configs[used_versions[-1] - 1]
        cat = catalog()
        plabel = cat["providers"][cfg.provider]["label"]
        elabel = next((e["label"] for e in cat["embeddings"] if e["id"] == cfg.embedding_model), cfg.embedding_model)
        note = ""
        if len(used_versions) > 1:
            note = (f"The included answers used configuration versions {', '.join(map(str, used_versions))}. "
                    f"The table shows version {used_versions[-1]}; each answer below lists its version and "
                    "the settings that differed.")
        qa = []
        for q, a in pairs:
            acfg = s.configs[(a.config_version or 1) - 1]
            diffs = [f"{k}={getattr(acfg, k)}" for k in RagConfig.model_fields
                     if k != "system_prompt" and getattr(acfg, k) != getattr(cfg, k)]
            rating = {"up": "Helpful", "down": "Not helpful"}.get(a.rating or "", "Not rated")
            cost = f"${a.cost_estimate:.4f}" if a.cost_estimate is not None else "cost n/a"
            meta = (f"{a.model} · {a.latency_ms or 0} ms · {a.tokens_in or 0} in / {a.tokens_out or 0} out tokens · "
                    f"{cost} · {rating} · config v{a.config_version}" + (f" ({', '.join(diffs)})" if diffs else ""))
            if a.rating_comment:
                meta += f" · comment: {a.rating_comment}"
            qa.append({"question": q.content, "answer": a.content + (" [stopped]" if a.stopped else ""),
                       "sources": a.sources, "meta": meta})
        answers = [a for _, a in pairs]
        rated = [a for a in answers if a.rating]
        costs = [a.cost_estimate for a in answers if a.cost_estimate is not None]
        metrics = {
            "Avg latency": f"{(sum(a.latency_ms or 0 for a in answers) / len(answers) / 1000):.2f} s" if answers else "n/a",
            "Total tokens": f"{sum((a.tokens_in or 0) + (a.tokens_out or 0) for a in answers):,}",
            "Est. cost": f"${sum(costs):.4f}" if costs and len(costs) == len(answers) else "n/a",
            "Rated helpful": f"{sum(1 for a in rated if a.rating == 'up')} of {len(rated)}" if rated else "none rated",
        }
        model = report_pdf.ReportModel(
            report_id=rep.id.upper().replace("RPT_", "RPT-"), generated_at=datetime.now(timezone.utc),
            username=s.username, email=s.email,
            session_started=datetime.fromtimestamp(s.started_at, timezone.utc),
            identity_note="Self-declared, not verified (prototype)",
            document={"filename": doc.filename, "size_kb": max(1, doc.size_bytes // 1024), "pages": len(doc.pages),
                      "word_count": doc.word_count, "chunk_count": len(doc.chunks),
                      "uploaded": datetime.fromtimestamp(doc.created_at, timezone.utc).strftime("%d %b %Y, %H:%M UTC")},
            summary=summary["summary"], key_topics=summary["key_topics"], entities=summary["entities"],
            config_rows=_config_rows(cfg, plabel, elabel), config_note=note, qa=qa, metrics=metrics,
            recommendation=body.recommendation.strip(),
        )
        rep.pdf = await asyncio.to_thread(report_pdf.render, model)
        stem = re.sub(r"[^A-Za-z0-9_-]+", "_", doc.filename.rsplit(".", 1)[0])[:60]
        rep.filename = f"RAG_Report_{stem}_{model.report_id}.pdf"
        rep.status = "ready"
        rep.expires_at = time.time() + get_settings().report_ttl_minutes * 60
    except ProviderError as e:
        rep.status, rep.error = "failed", e.message
    except Exception as e:  # noqa: BLE001
        import logging
        logging.getLogger("rag").exception("report failed")
        rep.status, rep.error = "failed", f"Report failed: {type(e).__name__}"


@router.post("/session/reports", status_code=202)
async def create_report(body: ReportBody, s: SessionData = Depends(get_session)):
    doc = _doc(s, body.document_id)
    if doc.status != "ready":
        raise api_error(409, "not_ready", "The document is not ready.")
    cfg = s.config
    if (catalog()["providers"][cfg.provider].get("needs_key")) and not key_for(s, cfg.provider):
        raise api_error(412, "no_key", "Add a key for the selected provider to generate the summary.")
    rep = Report(id=new_id("rpt"))
    s.reports[rep.id] = rep
    spawn(s, _build_report(s, rep, body))
    audit(s, "report_requested", doc=doc.id)
    return {"report_id": rep.id, "status": rep.status}


@router.get("/session/reports/{rep_id}")
def report_status(rep_id: str, s: SessionData = Depends(get_session)):
    rep = s.reports.get(rep_id)
    if rep is None:
        raise api_error(404, "not_found", "Report not found or already downloaded.")
    return {"report_id": rep.id, "status": rep.status, "error": rep.error, "filename": rep.filename}


@router.get("/session/reports/{rep_id}/download")
def download_report(rep_id: str, s: SessionData = Depends(get_session)):
    rep = s.reports.get(rep_id)
    if rep is None or rep.status != "ready" or rep.pdf is None:
        raise api_error(404, "not_found", "Report not found or already downloaded.")
    pdf, name = rep.pdf, rep.filename
    del s.reports[rep_id]  # one download, then gone
    audit(s, "report_downloaded")
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})
