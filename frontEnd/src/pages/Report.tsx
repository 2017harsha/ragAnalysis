import { useEffect, useState } from "react";
import { api, ApiError, type Message } from "../api";
import type { AppState } from "../App";
import { Banner, PageHeader, Spinner, fmtBytes } from "../ui";

const SECTIONS = ["Prepared by", "Document", "AI-generated summary", "Configuration tested", "Metrics", "Test evidence (Q&A)", "Recommendation"];

export default function Report({ s }: { s: AppState }) {
  const doc = s.docs.find((d) => d.id === s.activeId);
  const [msgs, setMsgs] = useState<Message[]>([]);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ tone: "ok" | "error" | "info"; text: string } | null>(null);

  useEffect(() => {
    if (!doc) return;
    api.chat(doc.id).then((r) => {
      setMsgs(r.messages);
      setPicked(new Set(r.messages.filter((m) => m.role === "assistant").map((m) => m.id)));
    });
  }, [doc?.id]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!doc || !s.cfg) return <><PageHeader step={5} title="Report" /><Banner tone="warn">Select a ready document first.</Banner></>;

  const pairs: { q: Message; a: Message }[] = [];
  msgs.forEach((m, i) => { if (m.role === "assistant" && msgs[i - 1]?.role === "user") pairs.push({ q: msgs[i - 1], a: m }); });
  const chosen = pairs.filter((p) => picked.has(p.a.id));
  const toggle = (id: string) => setPicked((p) => { const n = new Set(p); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  const cfg = s.cfg.config;
  const avgLatency = chosen.length ? chosen.reduce((t, p) => t + (p.a.latency_ms ?? 0), 0) / chosen.length / 1000 : 0;
  const rated = chosen.filter((p) => p.a.rating);

  const generate = async () => {
    setBusy(true);
    setMsg({ tone: "info", text: "Writing the summary and building the PDF…" });
    try {
      const { report_id } = await api.createReport(doc.id, Array.from(picked), note);
      let st = await api.reportStatus(report_id);
      for (let i = 0; i < 240 && st.status === "generating"; i++) {
        await new Promise((r) => setTimeout(r, 500));
        st = await api.reportStatus(report_id);
      }
      if (st.status !== "ready") throw new Error(st.error ?? "The report could not be generated.");
      const blob = await api.downloadReport(report_id);
      const url = URL.createObjectURL(blob);
      const a = Object.assign(document.createElement("a"), { href: url, download: st.filename });
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 2000);
      setMsg({ tone: "ok", text: `Downloaded ${st.filename}. The server has deleted its copy.` });
    } catch (e) {
      setMsg({ tone: "error", text: e instanceof ApiError || e instanceof Error ? e.message : "Report failed." });
    } finally { setBusy(false); }
  };

  return (
    <>
      <PageHeader step={5} title="Generate report" subtitle="A PDF of the configuration you tested, the evidence behind it and your recommendation. It is built in memory and deleted after you download it."
        action={<button className="btn-primary" onClick={generate} disabled={busy}>{busy && <Spinner />} Generate & download PDF</button>} />
      {msg && <div className="mb-5"><Banner tone={msg.tone}>{msg.text}</Banner></div>}

      <div className="grid lg:grid-cols-[1fr_420px] gap-5">
        <div className="space-y-5">
          <section className="card p-6">
            <h2 className="font-semibold mb-3">Sections</h2>
            <div className="grid sm:grid-cols-2 gap-2">
              {SECTIONS.map((t) => <label key={t} className="flex items-center gap-2 text-sm"><input type="checkbox" checked readOnly className="accent-[#3B4CCA]" />{t}</label>)}
            </div>
            <p className="text-xs text-muted mt-3">All sections are included in the prototype. API keys never appear in the report.</p>
          </section>

          <section className="card p-6">
            <div className="flex items-center justify-between mb-3">
              <h2 className="font-semibold">Q&A evidence</h2>
              <div className="text-xs space-x-3">
                <button className="text-brand font-medium" onClick={() => setPicked(new Set(pairs.map((p) => p.a.id)))}>Select all</button>
                <button className="text-muted" onClick={() => setPicked(new Set())}>None</button>
              </div>
            </div>
            {!pairs.length && <div className="text-sm text-muted">No answers yet. Ask questions in the Chat step first.</div>}
            <div className="space-y-2 max-h-[360px] overflow-y-auto">
              {pairs.map(({ q, a }) => (
                <label key={a.id} className="flex gap-3 p-3 border border-line rounded-lg cursor-pointer hover:bg-gray-50">
                  <input type="checkbox" className="mt-0.5 accent-[#3B4CCA]" checked={picked.has(a.id)} onChange={() => toggle(a.id)} />
                  <div className="min-w-0 text-sm">
                    <div className="font-medium">{q.content}</div>
                    <div className="text-muted text-xs line-clamp-2 mt-0.5">{a.content}</div>
                    <div className="text-[11px] text-muted mt-1">v{a.config_version} · {a.rating === "up" ? "👍 helpful" : a.rating === "down" ? "👎 not helpful" : "not rated"}</div>
                  </div>
                </label>
              ))}
            </div>
          </section>

          <section className="card p-6">
            <label className="label" htmlFor="rec">Recommendation note</label>
            <textarea id="rec" className="input h-24 py-2 resize-y" maxLength={1000} value={note} onChange={(e) => setNote(e.target.value)}
              placeholder="For example: Use this configuration for the support FAQ bot; raise top-k for long policy documents." />
            <div className="text-[11px] text-muted text-right">{note.length} / 1000</div>
          </section>
        </div>

        <aside className="card p-6 h-fit lg:sticky lg:top-8">
          <div className="text-[11px] font-semibold uppercase tracking-wide text-muted mb-3">Preview</div>
          <h3 className="text-lg font-bold">RAG Configuration Report</h3>
          <div className="text-xs text-muted mb-4">{doc.filename}</div>
          <Row k="Prepared by" v={`${s.me.username} · ${s.me.email}`} />
          <Row k="Document" v={`${fmtBytes(doc.size_bytes)} · ${doc.pages} pages · ${doc.chunk_count} chunks`} />
          <Row k="Model" v={cfg.model} />
          <Row k="Retrieval" v={`top-k ${cfg.top_k} · ${cfg.search_type} · chunk ${cfg.chunk_size}/${cfg.chunk_overlap}`} />
          <Row k="Generation" v={`temp ${cfg.temperature} · top-p ${cfg.top_p} · max ${cfg.max_tokens}`} />
          <div className="grid grid-cols-3 gap-2 my-4">
            <Metric k="Q&A pairs" v={String(chosen.length)} />
            <Metric k="Avg latency" v={chosen.length ? `${avgLatency.toFixed(2)} s` : "–"} />
            <Metric k="Helpful" v={rated.length ? `${rated.filter((p) => p.a.rating === "up").length}/${rated.length}` : "–"} />
          </div>
          <div className="text-xs text-muted">The summary is written by the selected model when you generate the report.</div>
          {note && <div className="mt-4 text-sm border-l-2 border-brand pl-3">{note}</div>}
        </aside>
      </div>
    </>
  );
}

const Row = ({ k, v }: { k: string; v: string }) => (
  <div className="flex justify-between gap-4 py-2 border-b border-line text-sm"><span className="text-muted shrink-0">{k}</span><span className="text-right truncate">{v}</span></div>
);
const Metric = ({ k, v }: { k: string; v: string }) => (
  <div className="rounded-lg bg-page p-2.5 text-center"><div className="text-[10px] text-muted">{k}</div><div className="font-semibold text-sm">{v}</div></div>
);
