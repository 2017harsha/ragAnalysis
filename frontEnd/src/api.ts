// Thin client for the FastAPI backend. Every write carries X-Requested-With,
// which the backend requires as its CSRF check.

export type Me = { username: string; email: string; verified: boolean; started_at: number; expires_at: number; idle_minutes: number };

export type DocMeta = {
  id: string; filename: string; size_bytes: number;
  status: "uploading" | "extracting" | "chunking" | "embedding" | "ready" | "failed";
  progress: number; error: string | null; warning: string | null;
  pages: number; word_count: number; chunk_count: number | null; index_version: number; created_at: number;
};

export type RagConfig = {
  provider: string; model: string; embedding_model: string;
  temperature: number; top_p: number; top_k: number; chunk_size: number; chunk_overlap: number;
  similarity_threshold: number; search_type: "similarity" | "mmr"; max_tokens: number;
  memory_window: number; system_prompt: string;
};

export type ConfigPayload = { config: RagConfig; version: number; defaults: RagConfig; reindexing: boolean; unsupported: string[] };

export type Provider = {
  id: string; label: string; description: string; needs_key: boolean; capabilities: string[];
  models: { id: string; label: string; max_output_tokens: number; priced: boolean }[];
};
export type ModelOption = { id: string; label: string; context_window: number | null; max_output_tokens: number; price_in: number | null; price_out: number | null };
export type ModelList = { source: "live" | "default"; reason?: string; message?: string; checked_at?: number; models: ModelOption[] };
export type Catalog = { providers: Provider[]; embeddings: { id: string; label: string; provider: string }[]; default_system_prompt: string };

export type Source = { chunk_index: number; page: number; score: number; text: string; tag?: string };
export type Message = {
  id: string; role: "user" | "assistant"; content: string; created_at: number; sources: Source[];
  model: string | null; tokens_in: number | null; tokens_out: number | null; latency_ms: number | null;
  cost_estimate: number | null; memory_turns_sent: number | null; config_version: number | null;
  rating: "up" | "down" | null; rating_comment: string | null; stopped: boolean;
};

export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string, public field?: string) { super(message); }
}

const WRITE = { "X-Requested-With": "rag-lab" };

async function req<T>(method: string, path: string, body?: unknown, extra: RequestInit = {}): Promise<T> {
  const headers: Record<string, string> = { ...WRITE };
  let payload: BodyInit | undefined;
  if (body instanceof Blob || body instanceof ArrayBuffer) payload = body as BodyInit;
  else if (body !== undefined) { headers["Content-Type"] = "application/json"; payload = JSON.stringify(body); }
  const res = await fetch(`/api${path}`, { method, headers: { ...headers, ...(extra.headers as object) }, body: payload, credentials: "same-origin", signal: extra.signal });
  if (!res.ok) {
    let err = { code: "error", message: res.statusText, field: undefined as string | undefined };
    try { err = (await res.json()).error ?? err; } catch { /* not JSON */ }
    if (res.status === 401) window.dispatchEvent(new Event("session-ended"));
    throw new ApiError(res.status, err.code, err.message, err.field);
  }
  const type = res.headers.get("content-type") ?? "";
  return (type.includes("json") ? res.json() : res.blob()) as Promise<T>;
}

export const api = {
  me: () => req<Me>("GET", "/auth/me"),
  start: (username: string, email: string) => req<Me>("POST", "/session/start", { username, email }),
  logout: () => req<{ ended: boolean }>("POST", "/auth/logout"),

  documents: () => req<{ active_document_id: string | null; documents: DocMeta[] }>("GET", "/session/documents"),
  upload: (file: File) => req<DocMeta>("POST", "/session/documents", file, {
    headers: { "X-Filename": encodeURIComponent(file.name), "Content-Type": "application/octet-stream" },
  }),
  activate: (id: string) => req("POST", `/session/documents/${id}/activate`),
  deleteDoc: (id: string) => req<{ active_document_id: string | null }>("DELETE", `/session/documents/${id}`),
  retryDoc: (id: string) => req<DocMeta>("POST", `/session/documents/${id}/retry`),
  starters: (id: string) => req<{ questions: string[] }>("GET", `/session/documents/${id}/starters`),

  config: () => req<ConfigPayload>("GET", "/session/config"),
  putConfig: (patch: Partial<RagConfig>) => req<ConfigPayload>("PUT", "/session/config", patch),
  resetConfig: () => req<ConfigPayload>("POST", "/session/config/reset"),

  providers: () => req<Catalog>("GET", "/providers"),
  keys: () => req<{ keys: Record<string, { last4: string | null; source: string }> }>("GET", "/session/keys"),
  models: (provider: string, refresh = false) => req<ModelList>("GET", `/session/providers/${provider}/models${refresh ? "?refresh=true" : ""}`),
  putKey: (provider: string, key: string) => req<{ last4: string; latency_ms: number; model_count: number }>("PUT", `/session/keys/${provider}`, { key }),
  deleteKey: (provider: string) => req("DELETE", `/session/keys/${provider}`),
  testKey: (provider: string) => req<{ ok: boolean; latency_ms: number }>("POST", `/session/keys/${provider}/test`),

  chat: (docId: string) => req<{ messages: Message[] }>("GET", `/session/chat/${docId}`),
  clearChat: (docId: string) => req("DELETE", `/session/chat/${docId}`),
  rate: (msgId: string, rating: "up" | "down" | null, comment?: string) =>
    req<Message>("PATCH", `/session/messages/${msgId}/rating`, { rating, comment }),

  createReport: (document_id: string, message_ids: string[], recommendation: string) =>
    req<{ report_id: string }>("POST", "/session/reports", { document_id, message_ids, recommendation }),
  reportStatus: (id: string) => req<{ status: string; error: string | null; filename: string }>("GET", `/session/reports/${id}`),
  downloadReport: (id: string) => req<Blob>("GET", `/session/reports/${id}/download`),
};

export type StreamHandlers = {
  onSources: (d: { user_message_id: string; message_id: string; sources: Source[] }) => void;
  onToken: (text: string) => void;
  onDone: (m: Message & { first_token_ms: number | null }) => void;
  onError: (e: { code: string; message: string }) => void;
};

/** POST a question and read the SSE stream. Abort the signal to stop. */
export async function ask(document_id: string, question: string, h: StreamHandlers, signal: AbortSignal) {
  const res = await fetch("/api/session/chat/messages", {
    method: "POST", signal, credentials: "same-origin",
    headers: { ...WRITE, "Content-Type": "application/json" },
    body: JSON.stringify({ document_id, question }),
  });
  if (!res.ok || !res.body) {
    let err = { code: "error", message: res.statusText };
    try { err = (await res.json()).error ?? err; } catch { /* ignore */ }
    h.onError(err);
    return;
  }
  const reader = res.body.getReader();
  const dec = new TextDecoder();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let i;
    while ((i = buf.indexOf("\n\n")) >= 0) {
      const block = buf.slice(0, i);
      buf = buf.slice(i + 2);
      const ev = /^event: (.*)$/m.exec(block)?.[1];
      const data = /^data: (.*)$/m.exec(block)?.[1];
      if (!ev || !data) continue;
      const d = JSON.parse(data);
      if (ev === "sources") h.onSources(d);
      else if (ev === "token") h.onToken(d.text);
      else if (ev === "done") h.onDone(d);
      else if (ev === "error") h.onError(d);
    }
  }
}
