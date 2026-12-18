"""Extraction, chunking, embedding and retrieval. All in memory."""
from __future__ import annotations

import io
import re

import numpy as np

from .providers import ProviderError, get_provider, local_hash_embed
from .store import Chunk, Document

ALLOWED = {
    "pdf": {"application/pdf"},
    "docx": {"application/vnd.openxmlformats-officedocument.wordprocessingml.document", "application/zip"},
    "txt": {"text/plain"},
    "md": {"text/markdown", "text/plain", "text/x-markdown"},
}


class IngestError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def sniff(filename: str, data: bytes) -> str:
    """Return the file kind, checking the bytes match the extension."""
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in ALLOWED:
        raise IngestError("unsupported_type", "Only PDF, DOCX, TXT and MD files are supported.", 415)
    if ext == "pdf" and not data.startswith(b"%PDF"):
        raise IngestError("type_mismatch", "This file is not a valid PDF.", 415)
    if ext == "docx" and not data.startswith(b"PK\x03\x04"):
        raise IngestError("type_mismatch", "This file is not a valid DOCX.", 415)
    if ext in ("txt", "md"):
        if b"\x00" in data[:4096]:
            raise IngestError("type_mismatch", "This file does not look like text.", 415)
    return ext


def extract(kind: str, data: bytes) -> list[str]:
    """Return text per page. DOCX, TXT and MD count as pages of about 500 words."""
    if kind == "pdf":
        import fitz  # PyMuPDF

        with fitz.open(stream=data, filetype="pdf") as doc:
            return [page.get_text("text") for page in doc]
    if kind == "docx":
        import docx

        d = docx.Document(io.BytesIO(data))
        paras = [p.text for p in d.paragraphs if p.text.strip()]
        for table in d.tables:
            for row in table.rows:
                paras.append(" | ".join(c.text.strip() for c in row.cells))
        return _pseudo_pages("\n".join(paras))
    text = data.decode("utf-8", errors="replace")
    return _pseudo_pages(text)


def _pseudo_pages(text: str, words_per_page: int = 500) -> list[str]:
    paras = text.split("\n")
    pages, cur, count = [], [], 0
    for p in paras:
        cur.append(p)
        count += len(p.split())
        if count >= words_per_page:
            pages.append("\n".join(cur))
            cur, count = [], 0
    if cur and "\n".join(cur).strip():
        pages.append("\n".join(cur))
    return pages or [""]


# Token counts are estimated at 4 characters per token, so the splitter works
# offline for every provider.
CHARS_PER_TOKEN = 4
_SEPARATORS = ["\n\n", "\n", ". ", " ", ""]


def split_text(text: str, chunk_tokens: int, overlap_tokens: int) -> list[tuple[int, int]]:
    """Recursive character splitter returning (start, end) offsets."""
    size = chunk_tokens * CHARS_PER_TOKEN
    overlap = overlap_tokens * CHARS_PER_TOKEN
    spans: list[tuple[int, int]] = []
    start = 0
    n = len(text)
    while start < n:
        end = min(start + size, n)
        if end < n:
            window = text[start:end]
            cut = -1
            for sep in _SEPARATORS[:-1]:
                pos = window.rfind(sep)
                if pos > size * 0.5:
                    cut = pos + len(sep)
                    break
            if cut > 0:
                end = start + cut
        if text[start:end].strip():
            spans.append((start, end))
        if end >= n:
            break
        start = max(end - overlap, start + 1)
    return spans


def chunk_pages(pages: list[str], chunk_tokens: int, overlap_tokens: int) -> list[Chunk]:
    full, starts = [], []
    pos = 0
    for p in pages:
        starts.append(pos)
        full.append(p)
        pos += len(p) + 1
    text = "\n".join(full)
    chunks = []
    for i, (a, b) in enumerate(split_text(text, chunk_tokens, overlap_tokens)):
        page = 1
        for idx, s in enumerate(starts):
            if s <= a:
                page = idx + 1
        chunks.append(Chunk(index=i, text=re.sub(r"[ \t]+", " ", text[a:b]).strip(), page=page))
    return chunks


async def embed_texts(embedding_model: str, texts: list[str], key_for) -> np.ndarray:
    provider, _, model = embedding_model.partition(":")
    if provider == "local":
        return local_hash_embed(texts)
    key = key_for(provider)
    if provider != "ollama" and not key:
        raise ProviderError("no_key", f"Add a {provider} key in step 3 to use {model} embeddings, "
                                      "or choose the local embedding model.")
    adapter = get_provider(provider, key)
    out = []
    for i in range(0, len(texts), 64):
        batch = texts[i:i + 64]
        last: Exception | None = None
        for attempt in range(3):
            try:
                out.append(await adapter.embed(batch, model))
                break
            except ProviderError as e:
                last = e
                if e.code not in ("rate_limited", "provider_error", "timeout"):
                    raise
                import asyncio
                await asyncio.sleep(1.5 * (attempt + 1))
        else:
            raise last  # type: ignore[misc]
    vecs = np.vstack(out).astype(np.float32)
    norms = np.linalg.norm(vecs, axis=1, keepdims=True)
    norms[norms == 0] = 1
    return vecs / norms


def retrieve(doc: Document, qvec: np.ndarray, top_k: int, threshold: float, search_type: str) -> list[dict]:
    if doc.vectors is None or not len(doc.chunks):
        return []
    q = qvec / (np.linalg.norm(qvec) or 1)
    sims = doc.vectors @ q
    scores = (sims + 1) / 2  # cosine mapped to 0..1
    if search_type == "mmr":
        n_cand = min(len(scores), max(4 * top_k, 20))
        cand = list(np.argsort(-scores)[:n_cand])
        chosen: list[int] = []
        lam = 0.5
        while cand and len(chosen) < top_k:
            best, best_val = None, -1e9
            for c in cand:
                redundancy = max((float(doc.vectors[c] @ doc.vectors[s]) for s in chosen), default=0.0)
                val = lam * float(sims[c]) - (1 - lam) * redundancy
                if val > best_val:
                    best, best_val = c, val
            chosen.append(best)
            cand.remove(best)
        order = chosen
    else:
        order = list(np.argsort(-scores)[:top_k])
    results = []
    for i in order:
        if float(scores[i]) < threshold:
            continue
        ch = doc.chunks[int(i)]
        results.append({"chunk_index": ch.index, "page": ch.page, "score": round(float(scores[i]), 3),
                        "text": ch.text})
    return results
