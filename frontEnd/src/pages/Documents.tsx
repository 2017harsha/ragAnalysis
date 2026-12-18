import { useRef, useState, type DragEvent } from "react";
import { api, ApiError } from "../api";
import type { AppState } from "../App";
import { Badge, Banner, PageHeader, Spinner, fmtBytes } from "../ui";

const STAGES = ["uploading", "extracting", "chunking", "embedding", "ready"] as const;
const MAX_MB = 20;
const OK_EXT = ["pdf", "docx", "txt", "md"];

export default function Documents({ s }: { s: AppState }) {
  const input = useRef<HTMLInputElement>(null);
  const [drag, setDrag] = useState(false);
  const [uploading, setUploading] = useState<string | null>(null);
  const [error, setError] = useState("");

  const send = async (files: FileList | null) => {
    if (!files?.length) return;
    setError("");
    for (const f of Array.from(files)) {
      const ext = f.name.split(".").pop()?.toLowerCase() ?? "";
      if (!OK_EXT.includes(ext)) { setError(`${f.name}: only PDF, DOCX, TXT and MD files are supported.`); continue; }
      if (f.size > MAX_MB * 1024 * 1024) { setError(`${f.name}: files must be ${MAX_MB} MB or smaller.`); continue; }
      setUploading(f.name);
      try { await api.upload(f); await s.refreshDocs(); }
      catch (e) { setError(`${f.name}: ${e instanceof ApiError ? e.message : "upload failed."}`); }
      finally { setUploading(null); }
    }
    if (input.current) input.current.value = "";
  };

  const onDrop = (e: DragEvent) => { e.preventDefault(); setDrag(false); send(e.dataTransfer.files); };
  const del = async (id: string, name: string) => {
    if (!confirm(`Remove ${name}? Its chat history will be removed too.`)) return;
    await api.deleteDoc(id); await s.refreshDocs();
  };
  const activate = async (id: string) => { await api.activate(id); await s.refreshDocs(); };
  const ready = s.docs.some((d) => d.status === "ready");
  const processing = s.docs.filter((d) => d.status !== "ready" && d.status !== "failed");

  return (
    <>
      <PageHeader step={1} title="Upload documents" subtitle="Add the document you want to test retrieval on. Up to 3 per session; they are held in memory only."
        action={<button className="btn-primary" disabled={!ready} onClick={() => s.go("parameters")}>Next: RAG parameters →</button>} />

      <div onDragOver={(e) => { e.preventDefault(); setDrag(true); }} onDragLeave={() => setDrag(false)} onDrop={onDrop}
        className={`card border-2 border-dashed ${drag ? "border-brand bg-brand-soft" : "border-gray-300"} p-10 text-center transition`}>
        <div className="mx-auto w-12 h-12 rounded-full bg-brand-soft text-brand grid place-items-center mb-3">
          <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M12 16V4" /><path d="M7 9l5-5 5 5" /><path d="M20 16v3a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2v-3" /></svg>
        </div>
        <div className="font-semibold">Drag and drop a file here</div>
        <div className="text-sm text-muted mt-1 mb-4">PDF, DOCX, TXT or MD · up to {MAX_MB} MB</div>
        <button className="btn-ghost" onClick={() => input.current?.click()} disabled={!!uploading || s.docs.length >= 3}>
          {uploading ? <><Spinner /> Uploading {uploading}…</> : "Browse files"}
        </button>
        <input ref={input} type="file" accept=".pdf,.docx,.txt,.md" multiple hidden onChange={(e) => send(e.target.files)} />
        {s.docs.length >= 3 && <div className="text-xs text-muted mt-3">The session holds 3 documents. Remove one to add another.</div>}
      </div>

      {error && <div className="mt-4"><Banner tone="error">{error}</Banner></div>}

      {processing.map((d) => {
        const idx = STAGES.indexOf(d.status as (typeof STAGES)[number]);
        return (
          <div key={d.id} className="card p-5 mt-4">
            <div className="flex justify-between text-sm mb-2">
              <span className="font-semibold">{d.filename}</span>
              <span className="text-muted">{Math.round(d.progress * 100)}%</span>
            </div>
            <div className="h-2 rounded-full bg-gray-100 overflow-hidden" role="progressbar" aria-valuenow={Math.round(d.progress * 100)} aria-valuemin={0} aria-valuemax={100}>
              <div className="h-full bg-brand transition-all" style={{ width: `${Math.max(5, d.progress * 100)}%` }} />
            </div>
            <div className="flex gap-5 mt-3 text-xs">
              {STAGES.map((st, i) => (
                <span key={st} className={i < idx ? "text-emerald-600" : i === idx ? "text-brand font-semibold" : "text-gray-400"}>
                  {i < idx ? "✓ " : ""}{st[0].toUpperCase() + st.slice(1)}
                </span>
              ))}
            </div>
          </div>
        );
      })}

      <div className="card mt-6 overflow-hidden">
        <div className="px-5 py-4 border-b border-line flex items-center justify-between">
          <h2 className="font-semibold">Session documents</h2>
          <span className="text-xs text-muted">The selected document is used in chat and the report.</span>
        </div>
        {s.docs.length === 0 ? (
          <div className="p-8 text-center text-sm text-muted">No documents yet.</div>
        ) : (
          <table className="w-full text-sm">
            <thead className="text-left text-xs text-muted bg-gray-50">
              <tr><th className="px-5 py-2.5 w-12">Use</th><th className="py-2.5">File</th><th>Size</th><th>Pages</th><th>Chunks</th><th>Status</th><th className="px-5" /></tr>
            </thead>
            <tbody>
              {s.docs.map((d) => (
                <tr key={d.id} className="border-t border-line">
                  <td className="px-5 py-3"><input type="radio" name="active" aria-label={`Use ${d.filename}`} checked={s.activeId === d.id} onChange={() => activate(d.id)} className="accent-[#3B4CCA]" /></td>
                  <td className="py-3 font-medium">{d.filename}
                    {d.warning && <div className="text-xs text-amber-700 font-normal mt-0.5">{d.warning}</div>}
                    {d.error && <div className="text-xs text-red-600 font-normal mt-0.5">{d.error}</div>}
                  </td>
                  <td className="text-muted">{fmtBytes(d.size_bytes)}</td>
                  <td className="text-muted">{d.pages || "–"}</td>
                  <td className="text-muted">{d.chunk_count ?? "–"}</td>
                  <td>{d.status === "ready" ? <Badge tone="ok">Ready</Badge> : d.status === "failed" ? <Badge tone="warn">Failed</Badge> : <Badge tone="brand">{d.status}…</Badge>}</td>
                  <td className="px-5 text-right whitespace-nowrap">
                    {d.status === "failed" && <button className="text-brand text-sm font-medium mr-4" onClick={() => api.retryDoc(d.id).then(s.refreshDocs)}>Retry</button>}
                    <button className="text-red-600 text-sm font-medium" onClick={() => del(d.id, d.filename)}>Delete</button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </>
  );
}
