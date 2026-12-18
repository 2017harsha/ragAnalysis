import { useEffect, useMemo, useState } from "react";
import { api, ApiError, type RagConfig } from "../api";
import type { AppState } from "../App";
import { Banner, PageHeader, Spinner, Tip } from "../ui";

type NumKey = "temperature" | "top_p" | "top_k" | "chunk_size" | "chunk_overlap" | "similarity_threshold" | "max_tokens" | "memory_window";
const FIELDS: Record<NumKey, { label: string; min: number; max: number; step: number; tip: string }> = {
  top_k: { label: "Top-k chunks", min: 1, max: 20, step: 1, tip: "How many passages are retrieved and given to the model for each question." },
  chunk_size: { label: "Chunk size (tokens)", min: 100, max: 2000, step: 50, tip: "Length of each passage. Smaller chunks are more precise; larger ones carry more context. Changing it re-indexes the document." },
  chunk_overlap: { label: "Chunk overlap (tokens)", min: 0, max: 500, step: 10, tip: "Text shared between neighbouring chunks so ideas are not cut in half. Must be smaller than chunk size. Changing it re-indexes." },
  similarity_threshold: { label: "Similarity threshold", min: 0, max: 1, step: 0.05, tip: "Passages scoring below this are dropped. 0 turns the filter off." },
  temperature: { label: "Temperature", min: 0, max: 2, step: 0.05, tip: "Randomness of the answer. Low values give focused, repeatable answers." },
  top_p: { label: "Top-p", min: 0, max: 1, step: 0.05, tip: "Nucleus sampling: the model only picks from the most likely words whose probabilities add up to this value." },
  max_tokens: { label: "Max output tokens", min: 64, max: 4096, step: 64, tip: "Upper limit on answer length." },
  memory_window: { label: "Memory window (turns)", min: 0, max: 50, step: 1, tip: "How many earlier question-and-answer pairs are sent with each new question. 0 means no memory." },
};
const INDEX_FIELDS: (keyof RagConfig)[] = ["chunk_size", "chunk_overlap", "embedding_model"];
const PRESET_KEY = "rag-lab-presets";
type Presets = Record<string, Partial<RagConfig>>;
const loadPresets = (): Presets => { try { return JSON.parse(localStorage.getItem(PRESET_KEY) || "{}"); } catch { return {}; } };

export default function Parameters({ s }: { s: AppState }) {
  const server = s.cfg?.config;
  const [draft, setDraft] = useState<RagConfig | null>(server ?? null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ tone: "ok" | "error" | "info"; text: string } | null>(null);
  const [presets, setPresets] = useState<Presets>(loadPresets);

  useEffect(() => { if (server) setDraft(server); }, [server]);
  const dirty = useMemo(() => !!draft && !!server && JSON.stringify(draft) !== JSON.stringify(server), [draft, server]);
  const reindexNeeded = !!draft && !!server && INDEX_FIELDS.some((k) => draft[k] !== server[k]);
  const reindexing = s.docs.some((d) => ["chunking", "embedding"].includes(d.status));

  if (!draft || !s.cfg || !s.catalog) return <div className="text-muted text-sm">Loading…</div>;
  const unsupported = new Set(s.cfg.unsupported);
  const set = <K extends keyof RagConfig>(k: K, v: RagConfig[K]) => setDraft({ ...draft, [k]: v });

  const apply = async (patch: Partial<RagConfig> = draft) => {
    setBusy(true); setMsg(null);
    try {
      const r = await api.putConfig(patch);
      s.setCfg(r);
      setMsg({ tone: "ok", text: r.reindexing ? `Saved as version ${r.version}. Re-indexing documents with the new chunk settings…` : `Saved as version ${r.version}.` });
      if (r.reindexing) s.refreshDocs();
    } catch (e) {
      setMsg({ tone: "error", text: e instanceof ApiError ? e.message : "Could not save." });
    } finally { setBusy(false); }
  };
  const reset = async () => {
    if (!confirm("Reset all parameters to their defaults?")) return;
    setBusy(true);
    try { const r = await api.resetConfig(); s.setCfg(r); setMsg({ tone: "ok", text: `Defaults restored (version ${r.version}).` }); if (r.reindexing) s.refreshDocs(); }
    finally { setBusy(false); }
  };
  const savePreset = () => {
    const name = prompt("Preset name")?.trim();
    if (!name) return;
    const { provider: _p, model: _m, ...rest } = draft;
    const next = { ...presets, [name]: rest };
    localStorage.setItem(PRESET_KEY, JSON.stringify(next));
    setPresets(next);
    setMsg({ tone: "info", text: `Preset "${name}" saved in this browser.` });
  };
  const loadPreset = (name: string) => { if (presets[name]) setDraft({ ...draft, ...presets[name] }); };
  const exportPresets = () => {
    const url = URL.createObjectURL(new Blob([JSON.stringify(presets, null, 2)], { type: "application/json" }));
    const a = Object.assign(document.createElement("a"), { href: url, download: "rag-lab-presets.json" });
    a.click(); URL.revokeObjectURL(url);
  };
  const importPresets = async (f?: File) => {
    if (!f) return;
    try { const next = { ...presets, ...JSON.parse(await f.text()) }; localStorage.setItem(PRESET_KEY, JSON.stringify(next)); setPresets(next); setMsg({ tone: "info", text: "Presets imported." }); }
    catch { setMsg({ tone: "error", text: "That file is not a valid presets file." }); }
  };

  const slider = (k: NumKey) => {
    const f = FIELDS[k];
    const off = unsupported.has(k);
    const bad = k === "chunk_overlap" && draft.chunk_overlap >= draft.chunk_size;
    return (
      <div key={k} className={`mb-5 ${off ? "opacity-50" : ""}`}>
        <div className="flex items-center justify-between mb-1.5">
          <label htmlFor={k} className="text-sm font-medium">{f.label}<Tip text={off ? `Not supported by the selected provider, so it is not sent. ${f.tip}` : f.tip} /></label>
          <input type="number" aria-label={`${f.label} value`} className={`w-20 h-8 rounded-md border px-2 text-sm text-right ${bad ? "border-red-400" : "border-line"}`}
            min={f.min} max={f.max} step={f.step} value={draft[k]} disabled={off}
            onChange={(e) => set(k, Number(e.target.value) as never)} />
        </div>
        <input id={k} type="range" className="w-full" min={f.min} max={f.max} step={f.step} value={draft[k]} disabled={off}
          onChange={(e) => set(k, Number(e.target.value) as never)} />
        <div className="flex justify-between text-[11px] text-muted"><span>{f.min}</span><span>{f.max}</span></div>
        {bad && <div className="text-xs text-red-600 mt-1">Overlap must be smaller than chunk size.</div>}
      </div>
    );
  };

  return (
    <>
      <PageHeader step={2} title="RAG parameters" subtitle="Tune retrieval and generation. Each saved change becomes a new configuration version, and every answer records the version it used."
        action={<button className="btn-primary" onClick={() => s.go("agents")}>Next: AI agents →</button>} />

      <div className="flex flex-wrap items-center gap-3 mb-5">
        <select className="input w-56" defaultValue="" onChange={(e) => { loadPreset(e.target.value); e.target.value = ""; }} aria-label="Load preset">
          <option value="" disabled>Load a preset…</option>
          {Object.keys(presets).map((n) => <option key={n}>{n}</option>)}
        </select>
        <button className="btn-ghost" onClick={savePreset}>Save as preset</button>
        <button className="btn-ghost" onClick={exportPresets} disabled={!Object.keys(presets).length}>Export</button>
        <label className="btn-ghost cursor-pointer">Import<input type="file" accept="application/json" hidden onChange={(e) => importPresets(e.target.files?.[0])} /></label>
        <div className="flex-1" />
        <span className="text-xs text-muted">Current: version {s.cfg.version}</span>
        <button className="btn-ghost" onClick={reset} disabled={busy}>Reset all</button>
        <button className="btn-primary" onClick={() => apply()} disabled={!dirty || busy || draft.chunk_overlap >= draft.chunk_size}>{busy && <Spinner />} Save changes</button>
      </div>

      {(reindexNeeded || reindexing) && (
        <div className="mb-5"><Banner tone="info">{reindexing ? "Re-indexing documents… chat uses the previous index until this finishes." : "Changing chunk size, overlap or the embedding model re-indexes your documents when you save. This takes a few seconds."}</Banner></div>
      )}
      {msg && <div className="mb-5"><Banner tone={msg.tone}>{msg.text}</Banner></div>}

      <div className="grid md:grid-cols-2 gap-5">
        <section className="card p-6">
          <h2 className="font-semibold mb-1">Retrieval</h2>
          <p className="text-xs text-muted mb-5">How passages are found in your document.</p>
          {slider("top_k")}
          {slider("chunk_size")}
          {slider("chunk_overlap")}
          {slider("similarity_threshold")}
          <label className="label">Search type<Tip text="Similarity returns the closest passages. MMR (maximal marginal relevance) also favours variety, so you get fewer near-duplicates." /></label>
          <div className="flex gap-2 mb-5">
            {(["similarity", "mmr"] as const).map((t) => (
              <button key={t} onClick={() => set("search_type", t)} className={`btn flex-1 border ${draft.search_type === t ? "border-brand bg-brand-soft text-brand" : "border-line bg-white"}`}>{t === "mmr" ? "MMR" : "Similarity"}</button>
            ))}
          </div>
          <label className="label" htmlFor="emb">Embedding model<Tip text="Turns text into vectors for search. The local model needs no key. Changing it re-indexes." /></label>
          <select id="emb" className="input" value={draft.embedding_model} onChange={(e) => set("embedding_model", e.target.value)}>
            {s.catalog.embeddings.map((e) => <option key={e.id} value={e.id}>{e.label}</option>)}
          </select>
        </section>

        <section className="card p-6">
          <h2 className="font-semibold mb-1">Generation</h2>
          <p className="text-xs text-muted mb-5">How the model writes its answer. Provider: <b>{s.catalog.providers.find((p) => p.id === draft.provider)?.label}</b> · {draft.model}</p>
          {slider("temperature")}
          {slider("top_p")}
          {slider("max_tokens")}
          {slider("memory_window")}
          <label className="label" htmlFor="sys">System prompt<Tip text="Instructions sent before every question." /></label>
          <textarea id="sys" className="input h-28 py-2 resize-y" maxLength={4000} value={draft.system_prompt} onChange={(e) => set("system_prompt", e.target.value)} />
          <div className="text-[11px] text-muted text-right">{draft.system_prompt.length} / 4000</div>
        </section>
      </div>
    </>
  );
}
