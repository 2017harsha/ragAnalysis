"""End-to-end API tests with the offline demo provider. Run: pytest -q"""
from __future__ import annotations

import io
import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.store import store

H = {"X-Requested-With": "rag-lab"}

PARAGRAPH = (
    "Annual plans can be refunded in full within 30 days of purchase. After 30 days, refunds are prorated "
    "for the unused months. Monthly plans are not refundable, but customers can cancel at any time and keep "
    "access until the end of the billing period. Payment methods accepted are credit cards, PayPal and bank "
    "transfer for annual invoices. Customer data is encrypted at rest with AES-256 and in transit with TLS. "
)


def make_pdf(pages: int = 3) -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setFont("Helvetica", 8)
    import re as _re

    sentences = [s for s in _re.split(r"(?<=\.)\s+", PARAGRAPH) if s.strip()]
    for p in range(pages):
        y = 800
        for i, s in enumerate(sentences):
            c.drawString(40, y, f"Section {p + 1}.{i + 1}. {s}")
            y -= 18
        c.showPage()
    c.save()
    return buf.getvalue()


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


def start(client, name="jsmith", email="j.smith@example.com"):
    r = client.post("/api/session/start", json={"username": name, "email": email}, headers=H)
    assert r.status_code == 200, r.text
    return r.json()


def upload(client, name, data):
    return client.post("/api/session/documents", content=data, headers={**H, "X-Filename": name,
                                                                         "Content-Type": "application/octet-stream"})


def wait_ready(client, doc_id, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        meta = client.get(f"/api/session/documents/{doc_id}").json()
        if meta["status"] in ("ready", "failed"):
            return meta
        time.sleep(0.1)
    raise AssertionError("document not ready in time")


def ask(client, doc_id, q):
    r = client.post("/api/session/chat/messages", json={"document_id": doc_id, "question": q}, headers=H)
    assert r.status_code == 200, r.text
    events = []
    for block in r.text.strip().split("\n\n"):
        lines = block.split("\n")
        ev = lines[0].removeprefix("event: ")
        import json
        events.append((ev, json.loads(lines[1].removeprefix("data: "))))
    return events


def test_routes_need_session(client):
    client.cookies.clear()
    assert client.get("/api/session/documents").status_code == 401
    assert client.get("/api/session/config").status_code == 401


def test_writes_need_csrf_header(client):
    r = client.post("/api/session/start", json={"username": "ab", "email": "a@b.co"})
    assert r.status_code == 403


def test_invalid_email(client):
    r = client.post("/api/session/start", json={"username": "ab", "email": "nope"}, headers=H)
    assert r.status_code == 422


def test_full_flow_and_wipe(client):
    start(client)
    r = upload(client, "Product_FAQ.pdf", make_pdf())
    assert r.status_code == 202, r.text
    doc = wait_ready(client, r.json()["id"])
    assert doc["status"] == "ready" and doc["chunk_count"] > 0 and doc["pages"] == 3

    events = ask(client, doc["id"], "What is the refund window for annual plans?")
    names = [e for e, _ in events]
    assert names[0] == "sources" and names[-1] == "done" and "token" in names
    done = events[-1][1]
    assert "30 days" in done["content"] and done["sources"] and done["memory_turns_sent"] == 0

    # Memory window: second question sends one prior pair.
    events = ask(client, doc["id"], "And for monthly plans?")
    assert events[-1][1]["memory_turns_sent"] == 1

    # Rating
    r = client.patch(f"/api/session/messages/{done['id']}/rating", json={"rating": "up"}, headers=H)
    assert r.json()["rating"] == "up"

    # Generation-only change keeps the index; index change re-indexes from stored text.
    v1 = client.get(f"/api/session/documents/{doc['id']}").json()["index_version"]
    r = client.put("/api/session/config", json={"temperature": 0.9}, headers=H)
    assert r.json()["reindexing"] is False
    r = client.put("/api/session/config", json={"chunk_size": 300, "chunk_overlap": 50}, headers=H)
    assert r.json()["reindexing"] is True
    doc2 = wait_ready(client, doc["id"])
    assert doc2["index_version"] == v1 + 1

    # Report: generated, downloaded once, then gone.
    r = client.post("/api/session/reports", json={"document_id": doc["id"], "recommendation": "Use for FAQ bot"},
                    headers=H)
    rid = r.json()["report_id"]
    for _ in range(100):
        st = client.get(f"/api/session/reports/{rid}").json()
        if st["status"] != "generating":
            break
        time.sleep(0.1)
    assert st["status"] == "ready", st
    pdf = client.get(f"/api/session/reports/{rid}/download")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    assert client.get(f"/api/session/reports/{rid}/download").status_code == 404

    import fitz
    text = "\n".join(p.get_text() for p in fitz.open(stream=pdf.content, filetype="pdf"))
    assert "j.smith@example.com" in text and "Use for FAQ bot" in text
    # Answers were produced with config v1, so the table shows v1 (temperature 0.2).
    assert "Temperature" in text and "0.2" in text and "config v1" in text

    # Logout wipes the session.
    sid_count = store.count()
    client.post("/api/auth/logout", headers=H)
    assert store.count() == sid_count - 1
    assert client.get("/api/session/documents").status_code == 401


def test_upload_validation(client):
    start(client)
    assert upload(client, "virus.pdf", b"MZ\x90\x00 not a pdf").status_code == 415
    assert upload(client, "notes.exe", b"hello").status_code == 415
    big = b"%PDF" + b"0" * (21 * 1024 * 1024)
    assert upload(client, "big.pdf", big).status_code == 413
    for i in range(3):
        assert upload(client, f"n{i}.txt", (PARAGRAPH * 3).encode()).status_code == 202
    assert upload(client, "n4.txt", b"one more document here").status_code == 409


def test_docx_and_md(client):
    import docx

    start(client)
    d = docx.Document()
    for _ in range(5):
        d.add_paragraph(PARAGRAPH)
    buf = io.BytesIO()
    d.save(buf)
    r = upload(client, "Policy.docx", buf.getvalue())
    assert wait_ready(client, r.json()["id"])["status"] == "ready"
    r = upload(client, "readme.md", ("# Title\n\n" + PARAGRAPH * 4).encode())
    assert wait_ready(client, r.json()["id"])["status"] == "ready"


def test_sessions_are_isolated(client):
    start(client, "alice", "alice@example.com")
    doc_id = upload(client, "a.txt", (PARAGRAPH * 3).encode()).json()["id"]
    with TestClient(app) as other:
        start(other, "bob", "bob@example.com")
        assert other.get(f"/api/session/documents/{doc_id}").status_code == 404


def test_config_validation(client):
    start(client)
    r = client.put("/api/session/config", json={"temperature": 3}, headers=H)
    assert r.status_code == 422 and "temperature" in r.json()["error"]["message"]
    r = client.put("/api/session/config", json={"chunk_overlap": 900, "chunk_size": 800}, headers=H)
    assert r.status_code == 422
    r = client.put("/api/session/config", json={"provider": "anthropic", "model": "claude-sonnet-5-5"}, headers=H)
    assert r.status_code == 200


def test_chat_needs_key_for_paid_provider(client):
    start(client)
    doc_id = upload(client, "a.txt", (PARAGRAPH * 3).encode()).json()["id"]
    wait_ready(client, doc_id)
    client.put("/api/session/config", json={"provider": "anthropic", "model": "claude-sonnet-5-5"}, headers=H)
    r = client.post("/api/session/chat/messages", json={"document_id": doc_id, "question": "hi"}, headers=H)
    assert r.status_code == 412


def test_nothing_written_to_disk(client, tmp_path):
    """Upload, chat and report must not create files in the backend folder.
    (The system temp folder is shared with other programs, so it is not watched;
    uploads avoid it by design because the raw body is read without multipart.)"""
    watch = [Path.cwd(), Path(__file__).parent]
    before = {p: set(os.listdir(p)) for p in watch}
    start(client)
    doc_id = upload(client, "a.pdf", make_pdf(2)).json()["id"]
    wait_ready(client, doc_id)
    ask(client, doc_id, "refund window?")
    rid = client.post("/api/session/reports", json={"document_id": doc_id}, headers=H).json()["report_id"]
    for _ in range(100):
        if client.get(f"/api/session/reports/{rid}").json()["status"] != "generating":
            break
        time.sleep(0.1)
    client.get(f"/api/session/reports/{rid}/download")
    for p in watch:
        new = set(os.listdir(p)) - before[p]
        new = {n for n in new if not n.startswith(("pytest", ".pytest", "__pycache__", "tmp"))}
        assert not new, f"new files in {p}: {new}"


def test_keys_never_echoed(client):
    from app.security import fernet
    from app.store import store as st

    start(client, "keyuser", "key@example.com")
    sid = [k for k, v in st._sessions.items() if v.username == "keyuser"][-1]  # noqa: SLF001
    s = st._sessions[sid]  # noqa: SLF001
    s.keys["openai"] = {"token": fernet().encrypt(b"sk-test-1234567890abcdef"), "last4": "cdef"}
    body = client.get("/api/session/keys").text
    assert "sk-test" not in body and "cdef" in body


def test_models_list_live_and_fallback(client, monkeypatch):
    """The dropdown shows the provider's live list when a key is saved, and the
    providers.yaml list (marked as default) when there is no key or the call fails."""
    from app import providers as P

    start(client, "modeluser", "models@example.com")
    r = client.get("/api/session/providers/groq/models").json()
    assert r["source"] == "default" and r["reason"] == "no_key" and r["models"]

    async def fake_list(self):
        return [{"id": "qwen/qwen3.8-27b", "label": "qwen/qwen3.8-27b", "context_window": 131072,
                 "max_output_tokens": 16384}, {"id": "openai/gpt-oss-120b", "label": "x"}]
    monkeypatch.setattr(P.GroqProvider, "list_models", fake_list)
    r = client.put("/api/session/keys/groq", json={"key": "gsk_test_1234567890"}, headers=H)
    assert r.status_code == 200 and r.json()["model_count"] == 2
    r = client.get("/api/session/providers/groq/models").json()
    assert r["source"] == "live"
    assert [m["id"] for m in r["models"]] == ["openai/gpt-oss-120b", "qwen/qwen3.8-27b"]  # yaml models first
    assert r["models"][0]["label"] == "GPT-OSS 120B" and r["models"][0]["price_in"] == 0.33
    # A live-only model is accepted by the config, and its limits come from the live list.
    r = client.put("/api/session/config", json={"provider": "groq", "model": "qwen/qwen3.8-27b"}, headers=H)
    assert r.status_code == 200

    async def failing_list(self):
        raise P.ProviderError("invalid_key", "Invalid API Key")
    monkeypatch.setattr(P.GroqProvider, "list_models", failing_list)
    r = client.put("/api/session/keys/groq", json={"key": "gsk_bad_1234567890"}, headers=H)
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_key"


def test_model_filter_drops_non_chat_models():
    from app.providers import _NON_CHAT

    for mid in ["text-embedding-3-small", "whisper-large-v3", "gpt-realtime-2.1", "gemini-3.8-flash-tts",
                "meta-llama/llama-prompt-guard-2-22m", "gpt-image-2.6-flare", "canopylabs/orpheus-v1-english"]:
        assert _NON_CHAT.search(mid), mid
    for mid in ["gpt-6.2-sol", "gemini-helium", "claude-opus-5-5", "openai/gpt-oss-120b", "qwen/qwen3.8-27b"]:
        assert not _NON_CHAT.search(mid), mid
