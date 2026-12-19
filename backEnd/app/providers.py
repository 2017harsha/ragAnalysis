"""LLM provider layer: one interface, one adapter per provider.

Adapters talk to each provider's REST API with httpx, so no vendor SDKs are
needed. Errors are mapped to common codes the UI can explain.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import AsyncIterator

import httpx
import numpy as np
import yaml

from .settings import get_settings

CONFIG_PATH = Path(__file__).parent / "config" / "providers.yaml"
TIMEOUT = httpx.Timeout(60.0, connect=10.0)


class ProviderError(Exception):
    """code is one of: invalid_key, rate_limited, timeout, model_not_found,
    context_too_long, no_key, provider_error."""

    def __init__(self, code: str, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retry_after = retry_after


@dataclass
class Delta:
    text: str = ""
    tokens_in: int | None = None
    tokens_out: int | None = None


@dataclass
class ChatParams:
    model: str
    temperature: float
    top_p: float
    top_k: int
    max_tokens: int
    system: str
    messages: list[dict] = field(default_factory=list)  # [{role, content}]
    context_chunks: list[dict] = field(default_factory=list)  # used by the demo provider


def load_catalog() -> dict:
    with open(CONFIG_PATH, encoding="utf-8") as f:
        return yaml.safe_load(f)


_catalog = load_catalog()


def catalog() -> dict:
    return _catalog


def model_info(provider: str, model: str) -> dict | None:
    p = _catalog["providers"].get(provider)
    if not p:
        return None
    return next((m for m in p["models"] if m["id"] == model), None)


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def estimate_cost(provider: str, model: str, tokens_in: int, tokens_out: int) -> float | None:
    info = model_info(provider, model)
    if not info or info.get("price_in") is None or info.get("price_out") is None:
        return None
    return round((tokens_in * info["price_in"] + tokens_out * info["price_out"]) / 1_000_000, 6)


def _raise_for_status(resp: httpx.Response, body: str = "") -> None:
    if resp.status_code < 400:
        return
    text = body or resp.text
    try:
        data = json.loads(text)
        msg = (data.get("error", {}) or {}).get("message") if isinstance(data.get("error"), dict) \
            else data.get("error") or data.get("message") or text
    except (ValueError, AttributeError):
        msg = text
    msg = str(msg)[:300]
    code = {401: "invalid_key", 403: "invalid_key", 404: "model_not_found", 429: "rate_limited"}.get(
        resp.status_code, "provider_error")
    if resp.status_code == 400 and re.search(r"context|too long|maximum.*tokens", msg, re.I):
        code = "context_too_long"
    retry = resp.headers.get("retry-after")
    raise ProviderError(code, msg, float(retry) if retry and retry.replace(".", "").isdigit() else None)


async def _iter_sse(resp: httpx.Response) -> AsyncIterator[dict]:
    async for line in resp.aiter_lines():
        if line.startswith("data:"):
            payload = line[5:].strip()
            if payload and payload != "[DONE]":
                try:
                    yield json.loads(payload)
                except ValueError:
                    continue


async def _stream_events(client: httpx.AsyncClient, url: str, body: dict, headers: dict,
                         optional: dict[str, str] | None = None) -> AsyncIterator[dict]:
    """POST and yield SSE events. If the provider rejects the request with a 400
    that names one of the optional fields (key -> regex), drop that field and retry.
    Newer models often refuse sampling or reasoning settings that older ones accept."""
    body = dict(body)
    optional = dict(optional or {})
    while True:
        async with client.stream("POST", url, json=body, headers=headers) as resp:
            if resp.status_code >= 400:
                text = (await resp.aread()).decode()
                drop = [k for k, rx in optional.items() if k in body and re.search(rx, text, re.I)] \
                    if resp.status_code == 400 else []
                if drop:
                    for k in drop:
                        body.pop(k, None)
                        optional.pop(k, None)
                    continue
                _raise_for_status(resp, text)
            async for ev in _iter_sse(resp):
                yield ev
            return


def _model(id_: str, label: str | None = None, context_window: int | None = None,
           max_output_tokens: int | None = None) -> dict:
    return {"id": id_, "label": label or id_, "context_window": context_window,
            "max_output_tokens": max_output_tokens}


_NON_CHAT = re.compile(r"embed|whisper|tts|transcri|audio|realtime|image|imagen|dall-e|moderation|"
                       r"speech|live|guard|safeguard|orpheus|veo|lyria|genie|omni|banana|aqa|"
                       r"computer-use|robotics|search|codex|deep-research|cyber|instruct|babbage|davinci", re.I)


class Provider:
    name = "base"

    def __init__(self, key: str | None):
        self.key = key

    async def chat(self, p: ChatParams) -> AsyncIterator[Delta]:  # pragma: no cover
        raise NotImplementedError
        yield Delta()

    async def embed(self, texts: list[str], model: str) -> np.ndarray:
        raise ProviderError("provider_error", f"{self.name} has no embedding API")

    async def list_models(self) -> list[dict] | None:
        """Chat models this key can use right now, from the provider's own models
        API. None means the provider has no such API. Raises ProviderError."""
        return None

    async def _get_json(self, url: str, headers: dict | None = None, params: dict | None = None) -> dict:
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT) as client:
                resp = await client.get(url, headers=headers or {}, params=params)
                _raise_for_status(resp)
                return resp.json()
        except httpx.TimeoutException as e:
            raise ProviderError("timeout", "The provider did not respond in time.") from e

    async def test(self, model: str) -> None:
        """Cheapest possible call; raises ProviderError on failure."""
        p = ChatParams(model=model, temperature=0, top_p=1, top_k=1, max_tokens=64,
                       system="Reply with OK.", messages=[{"role": "user", "content": "ping"}])
        async for _ in self.chat(p):
            pass


class DemoProvider(Provider):
    """Offline provider for trying the app without a key. It quotes the
    best-matching sentences from the retrieved passages."""
    name = "demo"

    async def chat(self, p: ChatParams) -> AsyncIterator[Delta]:
        question = p.messages[-1]["content"] if p.messages else ""
        question = question.rsplit("Question:", 1)[-1]
        if p.system.startswith("SUMMARY:") or p.system.startswith("STARTERS:"):
            text = _demo_special(p)
        elif not p.context_chunks:
            text = "I don't know. No passage in the document matched this question closely enough."
        else:
            text = _demo_answer(question, p.context_chunks)
        words = re.findall(r"\S+\s*", text)
        tokens_in = estimate_tokens(p.system + " ".join(m["content"] for m in p.messages))
        for w in words[: p.max_tokens]:
            yield Delta(text=w)
            await _sleep(0.01)
        yield Delta(tokens_in=tokens_in, tokens_out=estimate_tokens(text))

    async def test(self, model: str) -> None:
        return None


async def _sleep(seconds: float) -> None:
    import asyncio
    await asyncio.sleep(seconds)


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if len(s.strip()) > 20]


def _demo_answer(question: str, chunks: list[dict]) -> str:
    stop = {"what", "which", "when", "where", "does", "have", "with", "about", "this", "that", "there", "their", "your", "from"}
    stem = lambda w: w[:5]  # crude stemming: refund / refunded / refunds match
    q_terms = {stem(w) for w in re.findall(r"[a-z0-9]+", question.lower()) if len(w) > 3 and w not in stop}
    scored, seen = [], set()
    for i, c in enumerate(chunks):
        for s in _sentences(c["text"]):
            if s in seen:
                continue
            seen.add(s)
            terms = {stem(w) for w in re.findall(r"[a-z0-9]+", s.lower())}
            scored.append((len(q_terms & terms), -i, s, i + 1, c["page"]))
    scored.sort(reverse=True)
    picked = [x for x in scored[:3] if x[0] > 0] or scored[:2]
    if not picked:
        return "I don't know. The retrieved passages do not contain an answer."
    parts = [f"{s} [S{tag} p.{page}]" for _, _, s, tag, page in picked]
    return "Based on the document: " + " ".join(parts)


def _demo_special(p: ChatParams) -> str:
    text = " ".join(c["text"] for c in p.context_chunks)
    sents = _sentences(text)
    if p.system.startswith("STARTERS:"):
        heads = [s for s in sents if 25 < len(s) < 140][:3]
        qs = [f"What does the document say about \"{' '.join(h.split()[:6])}\"?" for h in heads]
        while len(qs) < 3:
            qs.append(["What is this document about?", "What are the key rules?", "Who is this document for?"][len(qs)])
        return json.dumps(qs[:3])
    summary = " ".join(sents[:8])[:1500] or "The document contains little extractable text."
    words = re.findall(r"[A-Za-z][A-Za-z\-]{4,}", text)
    freq: dict[str, int] = {}
    for w in words:
        freq[w.lower()] = freq.get(w.lower(), 0) + 1
    topics = [w for w, _ in sorted(freq.items(), key=lambda kv: -kv[1])[:6]]
    entities = sorted({w for w in re.findall(r"\b[A-Z][a-zA-Z]{2,}(?:\s[A-Z][a-zA-Z]{2,})*", text)})[:6]
    return json.dumps({"summary": "Demo summary (extractive): " + summary,
                       "key_topics": topics, "entities": entities})


class AnthropicProvider(Provider):
    name = "anthropic"
    url = "https://api.anthropic.com/v1/messages"

    async def chat(self, p: ChatParams) -> AsyncIterator[Delta]:
        # Current Claude models (Opus 4.7 and later) reject temperature, top_p and
        # top_k, and always think; thinking counts against max_tokens, so ask for
        # low effort. Older models that refuse effort get it dropped on retry.
        body = {"model": p.model, "max_tokens": p.max_tokens, "system": p.system,
                "messages": p.messages, "stream": True, "output_config": {"effort": "low"}}
        headers = {"x-api-key": self.key or "", "anthropic-version": "2023-06-01",
                   "content-type": "application/json"}
        tokens_in = tokens_out = None
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT) as client:
                async for ev in _stream_events(client, self.url, body, headers,
                                               {"output_config": r"output_config|effort"}):
                    t = ev.get("type")
                    if t == "message_start":
                        tokens_in = ev["message"].get("usage", {}).get("input_tokens")
                    elif t == "content_block_delta" and ev["delta"].get("type") == "text_delta":
                        yield Delta(text=ev["delta"]["text"])
                    elif t == "message_delta":
                        tokens_out = ev.get("usage", {}).get("output_tokens")
                    elif t == "error":
                        raise ProviderError("provider_error", ev.get("error", {}).get("message", "error"))
        except httpx.TimeoutException as e:
            raise ProviderError("timeout", "The provider did not respond in time.") from e
        yield Delta(tokens_in=tokens_in, tokens_out=tokens_out)

    async def list_models(self) -> list[dict]:
        headers = {"x-api-key": self.key or "", "anthropic-version": "2023-06-01"}
        data = await self._get_json("https://api.anthropic.com/v1/models", headers,
                                    {"limit": 1000, "lifecycle[]": "active"})
        return [_model(m["id"], m.get("display_name"), m.get("max_input_tokens"), m.get("max_tokens"))
                for m in data.get("data", []) if m.get("lifecycle", "active") == "active"]


class OpenAIProvider(Provider):
    name = "openai"
    base = "https://api.openai.com/v1"

    async def chat(self, p: ChatParams) -> AsyncIterator[Delta]:
        msgs = [{"role": "system", "content": p.system}] + p.messages
        body = {"model": p.model, "messages": msgs, "stream": True,
                "stream_options": {"include_usage": True}, "max_completion_tokens": p.max_tokens}
        body.update(self.extra_body(p))
        headers = {"Authorization": f"Bearer {self.key or ''}"}
        tokens_in = tokens_out = None
        optional = {"temperature": r"temperature", "top_p": r"top_p",
                    "reasoning_effort": r"reasoning_effort|reasoning\.effort|reasoning"}
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT) as client:
                async for ev in _stream_events(client, f"{self.base}/chat/completions", body, headers, optional):
                    for ch in ev.get("choices") or []:
                        text = (ch.get("delta") or {}).get("content")
                        if text:
                            yield Delta(text=text)
                    if ev.get("usage"):
                        tokens_in = ev["usage"].get("prompt_tokens")
                        tokens_out = ev["usage"].get("completion_tokens")
        except httpx.TimeoutException as e:
            raise ProviderError("timeout", "The provider did not respond in time.") from e
        yield Delta(tokens_in=tokens_in, tokens_out=tokens_out)

    def extra_body(self, p: ChatParams) -> dict:
        # GPT-4.x and older take sampling settings. Newer OpenAI models reason
        # first (reasoning tokens count against the limit) and reject sampling.
        if re.match(r"gpt-(3|4)", p.model):
            return {"temperature": p.temperature, "top_p": p.top_p}
        return {"reasoning_effort": "low"}

    async def list_models(self) -> list[dict]:
        data = await self._get_json(f"{self.base}/models", {"Authorization": f"Bearer {self.key or ''}"})
        now = time.time()
        out = []
        for m in data.get("data", []):
            mid = m["id"]
            if not re.match(r"(gpt-|chatgpt-|o\d)", mid) or _NON_CHAT.search(mid) or re.search(r"-pro\b", mid):
                continue
            shutdown = m.get("shutdown_date")
            if isinstance(shutdown, (int, float)) and shutdown < now:
                continue
            out.append(_model(mid))
        return sorted(out, key=lambda x: x["id"], reverse=True)

    async def embed(self, texts: list[str], model: str) -> np.ndarray:
        headers = {"Authorization": f"Bearer {self.key or ''}"}
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            resp = await client.post(f"{self.base}/embeddings", json={"model": model, "input": texts},
                                     headers=headers)
            _raise_for_status(resp)
            data = resp.json()["data"]
        return np.array([d["embedding"] for d in sorted(data, key=lambda d: d["index"])], dtype=np.float32)


class GeminiProvider(Provider):
    name = "gemini"
    base = "https://generativelanguage.googleapis.com/v1beta"

    async def chat(self, p: ChatParams) -> AsyncIterator[Delta]:
        contents = [{"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["content"]}]}
                    for m in p.messages]
        gen = {"temperature": p.temperature, "topP": p.top_p, "topK": p.top_k, "maxOutputTokens": p.max_tokens}
        body = {"contents": contents, "systemInstruction": {"parts": [{"text": p.system}]},
                "generationConfig": gen}
        # Gemini 3 and later think first, and thinking counts against maxOutputTokens.
        think = not p.model.startswith(("gemini-1", "gemini-2"))
        headers = {"x-goog-api-key": self.key or ""}
        url = f"{self.base}/models/{p.model}:streamGenerateContent?alt=sse"
        tokens_in = tokens_out = None
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT) as client:
                async for ev in self._stream(client, url, body, headers, think):
                    for cand in ev.get("candidates") or []:
                        for part in (cand.get("content") or {}).get("parts") or []:
                            if part.get("text"):
                                yield Delta(text=part["text"])
                    um = ev.get("usageMetadata")
                    if um:
                        tokens_in = um.get("promptTokenCount", tokens_in)
                        tokens_out = um.get("candidatesTokenCount", tokens_out)
        except httpx.TimeoutException as e:
            raise ProviderError("timeout", "The provider did not respond in time.") from e
        yield Delta(tokens_in=tokens_in, tokens_out=tokens_out)

    async def _stream(self, client, url: str, body: dict, headers: dict, think: bool) -> AsyncIterator[dict]:
        """Ask for a low thinking level; if the model refuses it, retry without."""
        attempts = []
        if think:
            attempts.append({"thinkingConfig": {"thinkingLevel": "low"}})
        attempts.append({})
        last: ProviderError | None = None
        for extra in attempts:
            b = {**body, "generationConfig": {**body["generationConfig"], **extra}}
            try:
                async for ev in _stream_events(client, url, b, headers):
                    yield ev
                return
            except ProviderError as e:
                if e.code != "provider_error" or not re.search(r"think", e.message, re.I):
                    raise
                last = e
        if last:
            raise last

    async def list_models(self) -> list[dict]:
        headers = {"x-goog-api-key": self.key or ""}
        out, token = [], None
        while True:
            params = {"pageSize": 1000, **({"pageToken": token} if token else {})}
            data = await self._get_json(f"{self.base}/models", headers, params)
            for m in data.get("models", []):
                mid = m.get("name", "").removeprefix("models/")
                if "generateContent" not in (m.get("supportedGenerationMethods") or []):
                    continue
                if _NON_CHAT.search(mid) or not mid.startswith("gemini") or "deprecat" in (m.get("description") or "").lower():
                    continue
                out.append(_model(mid, m.get("displayName"), m.get("inputTokenLimit"), m.get("outputTokenLimit")))
            token = data.get("nextPageToken")
            if not token:
                return out

    async def embed(self, texts: list[str], model: str) -> np.ndarray:
        headers = {"x-goog-api-key": self.key or ""}
        # One request per text, so each text gets its own vector. Gemini returns 3072
        # dimensions by default; 768 keeps the in-memory index small with little loss.
        reqs = [{"model": f"models/{model}", "content": {"parts": [{"text": t}]}, "outputDimensionality": 768}
                for t in texts]
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            resp = await client.post(f"{self.base}/models/{model}:batchEmbedContents",
                                     json={"requests": reqs}, headers=headers)
            _raise_for_status(resp)
        return np.array([e["values"] for e in resp.json()["embeddings"]], dtype=np.float32)


class GroqProvider(OpenAIProvider):
    """Groq serves an OpenAI-compatible chat API. It has no embeddings endpoint."""
    name = "groq"
    base = "https://api.groq.com/openai/v1"

    def extra_body(self, p: ChatParams) -> dict:
        body = {"temperature": p.temperature, "top_p": p.top_p}
        if p.model.startswith("openai/gpt-oss"):
            # GPT-OSS reasons first; reasoning tokens count against the limit.
            body["reasoning_effort"] = "low"
        return body

    async def list_models(self) -> list[dict]:
        data = await self._get_json(f"{self.base}/models", {"Authorization": f"Bearer {self.key or ''}"})
        return sorted((_model(m["id"], None, m.get("context_window"), m.get("max_completion_tokens"))
                       for m in data.get("data", [])
                       if m.get("active", True) and not _NON_CHAT.search(m["id"])),
                      key=lambda x: x["id"])

    async def embed(self, texts: list[str], model: str) -> np.ndarray:
        return await Provider.embed(self, texts, model)


class OllamaProvider(Provider):
    name = "ollama"

    @property
    def base(self) -> str:
        return get_settings().ollama_base_url.rstrip("/")

    async def chat(self, p: ChatParams) -> AsyncIterator[Delta]:
        msgs = [{"role": "system", "content": p.system}] + p.messages
        body = {"model": p.model, "messages": msgs, "stream": True,
                "options": {"temperature": p.temperature, "top_p": p.top_p, "top_k": p.top_k,
                            "num_predict": p.max_tokens}}
        tokens_in = tokens_out = None
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT) as client:
                async with client.stream("POST", f"{self.base}/api/chat", json=body) as resp:
                    if resp.status_code >= 400:
                        _raise_for_status(resp, (await resp.aread()).decode())
                    async for line in resp.aiter_lines():
                        if not line.strip():
                            continue
                        ev = json.loads(line)
                        text = (ev.get("message") or {}).get("content")
                        if text:
                            yield Delta(text=text)
                        if ev.get("done"):
                            tokens_in = ev.get("prompt_eval_count")
                            tokens_out = ev.get("eval_count")
        except httpx.ConnectError as e:
            raise ProviderError("provider_error", f"Cannot reach Ollama at {self.base}. Is it running?") from e
        except httpx.TimeoutException as e:
            raise ProviderError("timeout", "Ollama did not respond in time.") from e
        yield Delta(tokens_in=tokens_in, tokens_out=tokens_out)

    async def list_models(self) -> list[dict]:
        try:
            data = await self._get_json(f"{self.base}/api/tags")
        except httpx.ConnectError as e:
            raise ProviderError("provider_error", f"Cannot reach Ollama at {self.base}. Is it running?") from e
        return [_model(m["name"], f"{m['name']} (local)") for m in data.get("models", [])
                if "embed" not in m["name"]]

    async def embed(self, texts: list[str], model: str) -> np.ndarray:
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT) as client:
                resp = await client.post(f"{self.base}/api/embed", json={"model": model, "input": texts})
                _raise_for_status(resp)
        except httpx.ConnectError as e:
            raise ProviderError("provider_error", f"Cannot reach Ollama at {self.base}. Is it running?") from e
        return np.array(resp.json()["embeddings"], dtype=np.float32)


ADAPTERS: dict[str, type[Provider]] = {
    "demo": DemoProvider,
    "anthropic": AnthropicProvider,
    "openai": OpenAIProvider,
    "gemini": GeminiProvider,
    "groq": GroqProvider,
    "ollama": OllamaProvider,
}


def company_key(provider: str) -> str:
    s = get_settings()
    return {"openai": s.company_openai_key, "anthropic": s.company_anthropic_key,
            "gemini": s.company_gemini_key, "groq": s.company_groq_key}.get(provider, "")


def get_provider(name: str, key: str | None) -> Provider:
    cls = ADAPTERS.get(name)
    if cls is None:
        raise ProviderError("provider_error", f"Unknown provider: {name}")
    return cls(key)


# --- Local embeddings ------------------------------------------------------
_TOKEN_RE = re.compile(r"[a-z0-9]+")


def local_hash_embed(texts: list[str], dim: int = 1024) -> np.ndarray:
    """Offline embedding: hashed word unigrams and bigrams with log term
    frequency, L2-normalised. No key, no download, deterministic."""
    import hashlib

    out = np.zeros((len(texts), dim), dtype=np.float32)
    for row, text in enumerate(texts):
        words = _TOKEN_RE.findall(text.lower())
        feats = words + [f"{a}_{b}" for a, b in zip(words, words[1:])]
        for f in feats:
            h = int.from_bytes(hashlib.blake2b(f.encode(), digest_size=8).digest(), "little")
            out[row, h % dim] += 1.0 if (h >> 63) == 0 else -1.0
        out[row] = np.sign(out[row]) * np.log1p(np.abs(out[row]))
        n = np.linalg.norm(out[row])
        if n:
            out[row] /= n
    return out


def now_ms() -> int:
    return int(time.perf_counter() * 1000)
