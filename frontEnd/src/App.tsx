import { useCallback, useEffect, useState } from "react";
import { api, type Catalog, type ConfigPayload, type DocMeta, type Me } from "./api";
import { STEPS, type StepKey } from "./ui";
import Start from "./pages/Start";
import Documents from "./pages/Documents";
import Parameters from "./pages/Parameters";
import Agents from "./pages/Agents";
import Chat from "./pages/Chat";
import Report from "./pages/Report";

export type AppState = {
  me: Me;
  docs: DocMeta[];
  activeId: string | null;
  cfg: ConfigPayload | null;
  catalog: Catalog | null;
  keys: Record<string, { last4: string | null; source: string }>;
  refreshDocs: () => Promise<void>;
  refreshConfig: () => Promise<void>;
  refreshKeys: () => Promise<void>;
  setCfg: (c: ConfigPayload) => void;
  go: (s: StepKey) => void;
};

export default function App() {
  const [me, setMe] = useState<Me | null | undefined>(undefined);
  const [ended, setEnded] = useState(false);
  const [step, setStep] = useState<StepKey>("documents");
  const [docs, setDocs] = useState<DocMeta[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [cfg, setCfg] = useState<ConfigPayload | null>(null);
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [keys, setKeys] = useState<AppState["keys"]>({});

  useEffect(() => {
    api.me().then(setMe).catch(() => setMe(null));
    api.providers().then(setCatalog).catch(() => undefined);
    const onEnd = () => { setMe((m) => { if (m) setEnded(true); return null; }); };
    window.addEventListener("session-ended", onEnd);
    return () => window.removeEventListener("session-ended", onEnd);
  }, []);

  const refreshDocs = useCallback(async () => {
    const r = await api.documents();
    setDocs(r.documents);
    setActiveId(r.active_document_id);
  }, []);
  const refreshConfig = useCallback(async () => setCfg(await api.config()), []);
  const refreshKeys = useCallback(async () => setKeys((await api.keys()).keys), []);

  useEffect(() => {
    if (!me) return;
    refreshDocs(); refreshConfig(); refreshKeys();
  }, [me, refreshDocs, refreshConfig, refreshKeys]);

  // Poll while any document is still being processed.
  useEffect(() => {
    if (!me || !docs.some((d) => d.status !== "ready" && d.status !== "failed")) return;
    const t = setInterval(() => refreshDocs().catch(() => undefined), 700);
    return () => clearInterval(t);
  }, [me, docs, refreshDocs]);

  if (me === undefined) return <div className="min-h-screen grid place-items-center text-muted text-sm">Loading…</div>;
  if (me === null) return <Start ended={ended} onStarted={(m) => { setEnded(false); setStep("documents"); setMe(m); }} />;

  const logout = async () => {
    if (!confirm("End the session? Your documents, keys and chats will be deleted.")) return;
    await api.logout().catch(() => undefined);
    setDocs([]); setCfg(null); setKeys({}); setMe(null);
  };

  const state: AppState = { me, docs, activeId, cfg, catalog, keys, refreshDocs, refreshConfig, refreshKeys, setCfg, go: setStep };
  const ready = docs.some((d) => d.status === "ready");
  const locked = (k: StepKey) => (k === "chat" || k === "report") && !ready;

  return (
    <div className="min-h-screen flex">
      <aside className="w-60 shrink-0 bg-white border-r border-line flex flex-col sticky top-0 h-screen">
        <div className="px-5 h-16 flex items-center gap-2.5 border-b border-line">
          <div className="w-8 h-8 rounded-lg bg-brand text-white grid place-items-center text-sm font-bold">R</div>
          <div className="font-bold text-[15px]">RAG Parameter Lab</div>
        </div>
        <nav className="p-3 flex-1" aria-label="Steps">
          {STEPS.map((s) => {
            const active = s.key === step;
            const dis = locked(s.key);
            return (
              <button key={s.key} disabled={dis} onClick={() => setStep(s.key)} aria-current={active ? "page" : undefined}
                title={dis ? "Upload a document first" : undefined}
                className={`w-full flex items-center gap-3 px-3 h-10 rounded-lg text-sm mb-1 text-left transition ${active ? "bg-brand-soft text-brand font-semibold" : "text-gray-700 hover:bg-gray-50"} disabled:opacity-40 disabled:cursor-not-allowed`}>
                <span className={`w-6 h-6 rounded-full grid place-items-center text-xs font-semibold ${active ? "bg-brand text-white" : "bg-gray-100 text-gray-600"}`}>{s.n}</span>
                {s.label}
              </button>
            );
          })}
        </nav>
        <div className="px-4 py-3 text-[11px] text-muted border-t border-line">
          Session only. Nothing is saved after you log out or after {me.idle_minutes} minutes idle.
        </div>
        <div className="p-3 border-t border-line flex items-center gap-2.5">
          <div className="w-9 h-9 rounded-full bg-brand-soft text-brand grid place-items-center text-sm font-semibold uppercase">{me.username.slice(0, 2)}</div>
          <div className="min-w-0 flex-1">
            <div className="text-sm font-semibold truncate">{me.username}</div>
            <div className="text-xs text-muted truncate">{me.email}</div>
          </div>
          <button onClick={logout} aria-label="End session and log out" title="End session" className="w-8 h-8 rounded-lg grid place-items-center text-muted hover:bg-gray-100 hover:text-red-600">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4" /><path d="M16 17l5-5-5-5" /><path d="M21 12H9" /></svg>
          </button>
        </div>
      </aside>
      <main className="flex-1 min-w-0 p-8 max-w-[1240px]">
        {step === "documents" && <Documents s={state} />}
        {step === "parameters" && <Parameters s={state} />}
        {step === "agents" && <Agents s={state} />}
        {step === "chat" && <Chat s={state} />}
        {step === "report" && <Report s={state} />}
      </main>
    </div>
  );
}
