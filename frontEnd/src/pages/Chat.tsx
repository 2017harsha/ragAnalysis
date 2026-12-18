import { useEffect, useRef, useState } from "react";
import { api, ask, type Message, type Source } from "../api";
import type { AppState } from "../App";
import { Banner, PageHeader, Spinner } from "../ui";

type Live = { userId: string; answerId: string; question: string; text: string; sources: Source[] };

export default function Chat({ s }: { s: AppState }) {
  const doc = s.docs.find((d) => d.id === s.activeId);
  const [msgs, setMsgs] = useState<Message[]>([]);
  const [q, setQ] = useState("");
  const [live, setLive] = useState<Live | null>(null);
  const [pendingQ, setPendingQ] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [starters, setStarters] = useState<string[]>([]);
  const abort = useRef<AbortController | null>(null);
  const bottom = useRef<HTMLDivElement>(null);
  const cfg = s.cfg?.config;

  useEffect(() => {
    if (!doc || doc.status !== "ready") return;
    api.chat(doc.id).then((r) => setMsgs(r.messages)).catch(() => undefined);
    api.starters(doc.id).then((r) => setStarters(r.questions)).catch(() => setStarters([]));
  }, [doc?.id, doc?.status, doc?.index_version]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { bottom.current?.scrollIntoView({ behavior: "smooth", block: "end" }); }, [msgs, live?.text, pendingQ]);

  if (!doc) return <><PageHeader step={4} title="Chat test" /><Banner tone="warn">Select a ready document on the Documents step first.</Banner></>;
  if (!cfg) return null;

  const busy = !!pendingQ;
  const send = async (text: string) => {
    const question = text.trim();
    if (!question || busy) return;
    setError(""); setQ(""); setPendingQ(question);
    const ctrl = new AbortController();
    abort.current = ctrl;
    let current: Live | null = null;
    try {
      await ask(doc.id, question, {
        onSources: (d) => { current = { userId: d.user_message_id, answerId: d.message_id, question, text: "", sources: d.sources }; setLive(current); },
        onToken: (t) => { if (current) { current = { ...current, text: current.text + t }; setLive(current); } },
        onDone: () => undefined,
        onError: (e) => setError(e.code === "no_key" ? `${e.message}` : e.message),
      }, ctrl.signal);
    } catch (e) {
      if ((e as Error).name !== "AbortError") setError("The connection dropped. Try again.");
    } finally {
      // Reload from the server so stored messages (including a stopped partial answer) are shown as saved.
      await new Promise((r) => setTimeout(r, ctrl.signal.aborted ? 300 : 0));
      const r = await api.chat(doc.id).catch(() => null);
      if (r) setMsgs(r.messages);
      setLive(null); setPendingQ(null); abort.current = null;
    }
  };
  const stop = () => abort.current?.abort();
  const clear = async () => { if (confirm("Clear this chat?")) { await api.clearChat(doc.id); setMsgs([]); } };
  const rate = async (m: Message, r: "up" | "down") => {
    const next = m.rating === r ? null : r;
    let comment: string | undefined;
    if (next === "down") comment = prompt("What was wrong with this answer? (optional)") ?? undefined;
    const u = await api.rate(m.id, next, comment);
    setMsgs((all) => all.map((x) => (x.id === u.id ? u : x)));
  };

  // Messages older than the memory window are not sent with the next question.
  const answered = msgs.filter((m) => m.role === "assistant").length;
  const boundaryAfter = cfg.memory_window === 0 ? answered : Math.max(0, answered - cfg.memory_window);
  let seenAnswers = 0;

  return (
    <>
      <PageHeader step={4} title="Chat test" subtitle={`Ask questions about ${doc.filename}. Answers come only from retrieved passages.`}
        action={<button className="btn-primary" disabled={!answered} onClick={() => s.go("report")}>Next: Report →</button>} />

      <div className="flex flex-wrap gap-2 mb-4 items-center">
        <span className="text-xs text-muted mr-1">Active config v{s.cfg?.version}:</span>
        {[cfg.model, `temp ${cfg.temperature}`, `top-p ${cfg.top_p}`, `top-k ${cfg.top_k}`, `chunk ${cfg.chunk_size}/${cfg.chunk_overlap}`, cfg.search_type === "mmr" ? "MMR" : "similarity", `threshold ${cfg.similarity_threshold}`, `memory ${cfg.memory_window}`].map((c) => <span key={c} className="chip">{c}</span>)}
        <button className="text-xs text-brand font-medium ml-1" onClick={() => s.go("parameters")}>Edit</button>
      </div>

      <div className="card flex flex-col h-[calc(100vh-260px)] min-h-[420px]">
        <div className="px-5 py-3 border-b border-line flex items-center justify-between">
          <h2 className="font-semibold text-sm">Conversation</h2>
          <button className="text-xs text-muted hover:text-red-600" onClick={clear} disabled={!msgs.length || busy}>Clear chat</button>
        </div>
        <div className="flex-1 overflow-y-auto p-5 space-y-4" aria-live="polite">
          {!msgs.length && !pendingQ && <div className="text-center text-sm text-muted mt-10">Ask a question to test this configuration.</div>}
          {msgs.map((m) => {
            const divider = m.role === "user" && seenAnswers === boundaryAfter && boundaryAfter > 0 && boundaryAfter < answered + 1 && cfg.memory_window > 0;
            if (m.role === "assistant") seenAnswers++;
            return (
              <div key={m.id}>
                {divider && <div className="flex items-center gap-3 text-[11px] text-muted my-2"><div className="flex-1 border-t border-dashed border-gray-300" />Memory window starts here ({cfg.memory_window} turns)<div className="flex-1 border-t border-dashed border-gray-300" /></div>}
                {m.role === "user" ? <UserBubble text={m.content} /> : <Answer m={m} onRate={(r) => rate(m, r)} />}
              </div>
            );
          })}
          {pendingQ && (
            <>
              <UserBubble text={pendingQ} />
              <div className="max-w-[80%] rounded-2xl rounded-tl-sm bg-[#F3F4F6] px-4 py-3 text-sm whitespace-pre-wrap">
                {live?.text || <span className="text-muted inline-flex items-center gap-2"><Spinner /> Retrieving passages…</span>}
                {live && live.sources.length > 0 && <div className="text-[11px] text-muted mt-2">{live.sources.length} sources retrieved</div>}
              </div>
            </>
          )}
          <div ref={bottom} />
        </div>
        {error && <div className="px-5 pb-2"><Banner tone="error">{error}</Banner></div>}
        {starters.length > 0 && !msgs.length && !busy && (
          <div className="px-5 pb-2 flex flex-wrap gap-2 items-center">
            <span className="text-xs text-muted">Try:</span>
            {starters.map((t) => <button key={t} className="text-xs rounded-full border border-line px-3 py-1.5 hover:border-brand hover:text-brand" onClick={() => send(t)}>{t}</button>)}
          </div>
        )}
        <form className="p-4 border-t border-line flex gap-2 items-end" onSubmit={(e) => { e.preventDefault(); send(q); }}>
          <textarea className="input h-auto min-h-[44px] max-h-40 py-2.5 resize-none" rows={1} placeholder="Ask about the document…" value={q} maxLength={4000}
            aria-label="Question" onChange={(e) => setQ(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(q); } }} />
          {busy ? <button type="button" className="btn-dark h-11" onClick={stop}>■ Stop</button>
            : <button className="btn-primary h-11" disabled={!q.trim()}>Send</button>}
        </form>
      </div>
    </>
  );
}

function UserBubble({ text }: { text: string }) {
  return <div className="flex justify-end"><div className="max-w-[80%] rounded-2xl rounded-tr-sm bg-brand text-white px-4 py-2.5 text-sm whitespace-pre-wrap">{text}</div></div>;
}

function Answer({ m, onRate }: { m: Message; onRate: (r: "up" | "down") => void }) {
  const cost = m.cost_estimate == null ? "cost n/a" : `$${m.cost_estimate.toFixed(4)}`;
  return (
    <div className="max-w-[80%]">
      <div className="rounded-2xl rounded-tl-sm bg-[#F3F4F6] px-4 py-3 text-sm whitespace-pre-wrap leading-relaxed">
        {m.content || <span className="text-muted">(no answer)</span>}
        {m.stopped && <span className="text-xs text-muted"> [stopped]</span>}
      </div>
      {m.sources.length > 0 && (
        <details className="mt-1.5 text-xs">
          <summary className="cursor-pointer text-brand font-medium select-none">Sources ({m.sources.length})</summary>
          <div className="mt-2 space-y-2">
            {m.sources.map((src, i) => (
              <div key={i} className="border border-line rounded-lg p-2.5 bg-white">
                <div className="flex justify-between text-[11px] text-muted mb-1"><span className="font-semibold text-ink">S{i + 1} · page {src.page}</span><span>score {src.score.toFixed(2)}</span></div>
                <div className="text-gray-700 line-clamp-4">{src.text}</div>
              </div>
            ))}
          </div>
        </details>
      )}
      <div className="flex items-center gap-3 mt-1.5 text-[11px] text-muted">
        <span>{m.model} · {((m.latency_ms ?? 0) / 1000).toFixed(2)} s · {m.tokens_in ?? 0} in / {m.tokens_out ?? 0} out · {cost} · memory {m.memory_turns_sent ?? 0} · v{m.config_version}</span>
        <button aria-label="Helpful" aria-pressed={m.rating === "up"} onClick={() => onRate("up")} className={`hover:text-emerald-600 ${m.rating === "up" ? "text-emerald-600" : ""}`}>👍</button>
        <button aria-label="Not helpful" aria-pressed={m.rating === "down"} onClick={() => onRate("down")} className={`hover:text-red-600 ${m.rating === "down" ? "text-red-600" : ""}`}>👎</button>
      </div>
    </div>
  );
}
