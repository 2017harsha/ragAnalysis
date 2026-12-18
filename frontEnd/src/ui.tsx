import { useState, type ReactNode } from "react";

export const STEPS = [
  { n: 1, key: "documents", label: "Documents" },
  { n: 2, key: "parameters", label: "RAG parameters" },
  { n: 3, key: "agents", label: "AI agents & keys" },
  { n: 4, key: "chat", label: "Chat test" },
  { n: 5, key: "report", label: "Report" },
] as const;
export type StepKey = (typeof STEPS)[number]["key"];

export function PageHeader({ step, title, subtitle, action }: { step: number; title: string; subtitle?: string; action?: ReactNode }) {
  return (
    <div className="flex items-start justify-between gap-6 mb-6">
      <div>
        <div className="text-xs font-semibold uppercase tracking-wide text-brand mb-1">Step {step} of 5</div>
        <h1 className="text-[26px] font-bold leading-tight">{title}</h1>
        {subtitle && <p className="text-sm text-muted mt-1 max-w-2xl">{subtitle}</p>}
      </div>
      {action}
    </div>
  );
}

export function Tip({ text }: { text: string }) {
  const [open, setOpen] = useState(false);
  return (
    <span className="relative inline-block align-middle ml-1">
      <button type="button" aria-label="More info" className="w-4 h-4 rounded-full border border-gray-300 text-[10px] leading-none text-muted hover:border-brand hover:text-brand"
        onMouseEnter={() => setOpen(true)} onMouseLeave={() => setOpen(false)} onFocus={() => setOpen(true)} onBlur={() => setOpen(false)}>i</button>
      {open && (
        <span role="tooltip" className="absolute z-20 left-1/2 -translate-x-1/2 bottom-6 w-64 rounded-lg bg-ink text-white text-xs font-normal p-2.5 shadow-lg">{text}</span>
      )}
    </span>
  );
}

export function Banner({ tone = "info", children }: { tone?: "info" | "warn" | "error" | "ok"; children: ReactNode }) {
  const cls = {
    info: "bg-brand-soft text-brand border-brand/20",
    warn: "bg-amber-50 text-amber-800 border-amber-200",
    error: "bg-red-50 text-red-700 border-red-200",
    ok: "bg-emerald-50 text-emerald-700 border-emerald-200",
  }[tone];
  return <div role={tone === "error" ? "alert" : "status"} className={`border rounded-lg px-3.5 py-2.5 text-sm ${cls}`}>{children}</div>;
}

export function Badge({ tone, children }: { tone: "ok" | "muted" | "warn" | "brand"; children: ReactNode }) {
  const cls = { ok: "bg-emerald-50 text-emerald-700", muted: "bg-gray-100 text-gray-600", warn: "bg-amber-50 text-amber-700", brand: "bg-brand-soft text-brand" }[tone];
  return <span className={`inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium ${cls}`}>{children}</span>;
}

export function Spinner() {
  return <span className="inline-block w-4 h-4 border-2 border-current border-r-transparent rounded-full animate-spin" aria-hidden />;
}

export const fmtBytes = (b: number) => (b > 1024 * 1024 ? `${(b / 1024 / 1024).toFixed(1)} MB` : `${Math.max(1, Math.round(b / 1024))} KB`);
