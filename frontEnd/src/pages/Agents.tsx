import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, type ModelList } from "../api";
import type { AppState } from "../App";
import { Badge, Banner, PageHeader, Spinner } from "../ui";

const PARAMS = ["temperature", "top_p", "top_k", "max_tokens", "stream"];

export default function Agents({ s }: { s: AppState }) {
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState<"" | "save" | "test" | "delete">("");
  const [msg, setMsg] = useState<{ tone: "ok" | "error"; text: string } | null>(null);
  const [list, setList] = useState<ModelList | null>(null);
  const [loadingModels, setLoadingModels] = useState(false);
  const [modelNote, setModelNote] = useState("");
  const cfgRef = useRef(s.cfg);
  cfgRef.current = s.cfg;

  // Ask the provider which models this key can use right now, so the dropdown
  // never offers a model that has been retired or that the key cannot reach.
  const pid = s.cfg?.config.provider;
  const keySig = pid ? JSON.stringify(s.keys[pid] ?? null) : "";
  const loadModels = useCallback(async (refresh = false) => {
    if (!pid) return;
    setLoadingModels(true);
    try {
      const r = await api.models(pid, refresh);
      if (cfgRef.current?.config.provider !== pid) return;
      setList(r);
      const current = cfgRef.current?.config.model;
      if (r.source === "live" && r.models.length && !r.models.some((m) => m.id === current)) {
        s.setCfg(await api.putConfig({ model: r.models[0].id }));
        setModelNote(`${current} is not available to this key, so ${r.models[0].label} is selected instead.`);
      }
    } catch {
      setList(null);
    } finally { setLoadingModels(false); }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pid, keySig]);
  useEffect(() => { setList(null); setModelNote(""); loadModels(); }, [loadModels]);

  if (!s.cfg || !s.catalog) return <div className="text-muted text-sm">Loading…</div>;

  const cfg = s.cfg.config;
  const prov = s.catalog.providers.find((p) => p.id === cfg.provider)!;
  const keyInfo = s.keys[prov.id];

  const choose = async (pid: string) => {
    const p = s.catalog!.providers.find((x) => x.id === pid)!;
    setMsg(null); setKey("");
    try { s.setCfg(await api.putConfig({ provider: pid, model: p.models[0].id })); }
    catch (e) { setMsg({ tone: "error", text: e instanceof ApiError ? e.message : "Could not switch provider." }); }
  };
  const setModel = async (model: string) => { setModelNote(""); s.setCfg(await api.putConfig({ model })); };
  const options = list?.models ?? prov.models.map((m) => ({ id: m.id, label: m.label, price_in: m.priced ? 0 : null }));
  if (!options.some((m) => m.id === cfg.model)) options.unshift({ id: cfg.model, label: cfg.model, price_in: null });
  const priced = options.find((m) => m.id === cfg.model)?.price_in != null;
  const checked = list?.checked_at ? new Date(list.checked_at * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "";
  const listNote = loadingModels ? "Checking which models are available…"
    : list?.source === "live" ? `${list.models.length} models available ${prov.needs_key ? "to your key" : "on this machine"}, from ${prov.label}'s live model list · checked ${checked}.`
    : list?.reason === "no_key" ? "Showing the default list. Save your key to load the models your key can actually use."
    : list?.message ? `Could not load the live model list (${list.message}). Showing the default list.`
    : "";
  const run = async (kind: "save" | "test" | "delete") => {
    setBusy(kind); setMsg(null);
    try {
      if (kind === "save") { const r = await api.putKey(prov.id, key); setKey(""); setMsg({ tone: "ok", text: `Key ending ${r.last4} works (${r.latency_ms} ms)${r.model_count ? `: ${r.model_count} models available to it` : ""}. It is held for this session only.` }); }
      if (kind === "test") { const r = await api.testKey(prov.id); setMsg({ tone: "ok", text: `Connection OK · ${r.latency_ms} ms` }); }
      if (kind === "delete") { await api.deleteKey(prov.id); setMsg({ tone: "ok", text: "Key removed from the session." }); }
      await s.refreshKeys();
    } catch (e) {
      const text = e instanceof ApiError ? ({ invalid_key: "The provider rejected this key.", rate_limited: "Rate limited by the provider. Try again shortly." } as Record<string, string>)[e.code] ?? e.message : "Request failed.";
      setMsg({ tone: "error", text });
    } finally { setBusy(""); }
  };

  return (
    <>
      <PageHeader step={3} title="AI agents & keys" subtitle="Pick the model that answers your questions. Keys are encrypted in memory for this session and never shown again; only the last 4 characters are displayed."
        action={<button className="btn-primary" disabled={!s.docs.some((d) => d.status === "ready")} onClick={() => s.go("chat")}>Next: Chat test →</button>} />

      <div className="grid grid-cols-2 lg:grid-cols-3 xl:grid-cols-6 gap-3 mb-6" role="radiogroup" aria-label="Provider">
        {s.catalog.providers.map((p) => {
          const on = p.id === cfg.provider;
          const k = s.keys[p.id];
          return (
            <button key={p.id} role="radio" aria-checked={on} onClick={() => !on && choose(p.id)}
              className={`card p-4 text-left transition ${on ? "!border-brand ring-2 ring-brand/15" : "hover:border-gray-300"}`}>
              <div className="flex items-start justify-between">
                <span className={`w-4 h-4 rounded-full border-2 mt-0.5 ${on ? "border-brand bg-brand shadow-[inset_0_0_0_3px_white]" : "border-gray-300"}`} />
                {!p.needs_key ? <Badge tone="muted">No key needed</Badge> : k ? <Badge tone="ok">Key ••{k.last4 ?? "company"}</Badge> : <Badge tone="warn">No key</Badge>}
              </div>
              <div className="font-semibold mt-3">{p.label}</div>
              <div className="text-xs text-muted mt-0.5">{p.description}</div>
            </button>
          );
        })}
      </div>

      <div className="grid lg:grid-cols-[1fr_340px] gap-5">
        <section className="card p-6">
          <h2 className="font-semibold mb-5">{prov.label} settings</h2>
          <label className="label" htmlFor="model">Model</label>
          <select id="model" className="input" value={cfg.model} disabled={loadingModels} onChange={(e) => setModel(e.target.value)}>
            {options.map((m) => <option key={m.id} value={m.id}>{m.label}</option>)}
          </select>
          <div className="flex items-start justify-between gap-3 mt-2 mb-5">
            <p className="text-xs text-muted" aria-live="polite">{listNote}</p>
            {list?.source === "live" && <button className="text-xs text-brand hover:underline shrink-0" disabled={loadingModels} onClick={() => loadModels(true)}>Refresh list</button>}
          </div>
          {modelNote && <div className="mb-5"><Banner tone="info">{modelNote}</Banner></div>}

          {prov.needs_key ? (
            <>
              <label className="label" htmlFor="key">API key</label>
              <div className="flex gap-2 mb-2">
                <input id="key" type="password" autoComplete="off" className="input font-mono" value={key} onChange={(e) => setKey(e.target.value)}
                  placeholder={keyInfo?.last4 ? `•••••••••••• ${keyInfo.last4}` : keyInfo ? "Using the company key" : "Paste your key"} />
                <button className="btn-primary" disabled={key.trim().length < 8 || !!busy} onClick={() => run("save")}>{busy === "save" && <Spinner />}{keyInfo?.last4 ? "Update" : "Save"}</button>
              </div>
              <p className="text-xs text-muted mb-5">The key is checked with the provider before it is kept. It is deleted when the session ends.</p>
              <div className="flex gap-2">
                <button className="btn-dark" disabled={!keyInfo || !!busy} onClick={() => run("test")}>{busy === "test" && <Spinner />} Test connection</button>
                <button className="btn-danger" disabled={!keyInfo?.last4 || !!busy} onClick={() => run("delete")}>Delete key</button>
              </div>
            </>
          ) : (
            <>
              <Banner tone="info">{prov.id === "demo" ? "The demo provider runs offline and answers by quoting the best-matching passages. Use it to try the whole flow without a key." : "Ollama runs on your machine. Make sure it is running and the model is pulled."}</Banner>
              <button className="btn-dark mt-4" disabled={!!busy} onClick={() => run("test")}>{busy === "test" && <Spinner />} Test connection</button>
            </>
          )}
          {msg && <div className="mt-4"><Banner tone={msg.tone}>{msg.text}</Banner></div>}
        </section>

        <section className="card p-6">
          <h2 className="font-semibold mb-1">Parameter support</h2>
          <p className="text-xs text-muted mb-4">Unsupported parameters are not sent and are greyed out on the parameters page.</p>
          <ul className="space-y-2.5">
            {PARAMS.map((p) => {
              const ok = prov.capabilities.includes(p);
              return (
                <li key={p} className="flex items-center justify-between text-sm">
                  <span className="font-mono text-[13px]">{p}</span>
                  {ok ? <Badge tone="ok">Supported</Badge> : <Badge tone="muted">Not supported</Badge>}
                </li>
              );
            })}
          </ul>
          {prov.id === "anthropic" && <p className="text-xs text-muted mt-4">Current Claude models reject temperature, top-p and top-k and always think first, so the app sends none of them and asks for low thinking effort.</p>}
          {prov.id === "openai" && <p className="text-xs text-muted mt-4">GPT-5 and later reason before answering and reject temperature and top-p, so the app asks for low reasoning effort instead. GPT-4.x models still get temperature and top-p.</p>}
          {!priced && <p className="text-xs text-muted mt-4">No price is set for this model in providers.yaml, so cost shows as n/a.</p>}
        </section>
      </div>
    </>
  );
}
