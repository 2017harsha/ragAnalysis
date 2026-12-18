import { useState, type FormEvent } from "react";
import { api, ApiError, type Me } from "../api";
import { Banner, Spinner } from "../ui";

export default function Start({ ended, onStarted }: { ended: boolean; onStarted: (m: Me) => void }) {
  const [username, setUsername] = useState("");
  const [email, setEmail] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError("");
    if (username.trim().length < 2) return setError("Enter a username of at least 2 characters.");
    if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email.trim())) return setError("Enter a valid email address.");
    setBusy(true);
    try {
      onStarted(await api.start(username.trim(), email.trim()));
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not reach the server. Is the backend running?");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="min-h-screen grid place-items-center p-6">
      <div className="w-full max-w-[420px]">
        <div className="flex items-center gap-2.5 justify-center mb-6">
          <div className="w-9 h-9 rounded-lg bg-brand text-white grid place-items-center font-bold">R</div>
          <div className="font-bold text-lg">RAG Parameter Lab</div>
        </div>
        <form onSubmit={submit} className="card p-7 shadow-sm" noValidate>
          <h1 className="text-xl font-bold mb-1">Start a session</h1>
          <p className="text-sm text-muted mb-5">Enter your name and email. They appear on your report. Nothing is kept after the session ends.</p>
          {ended && <div className="mb-4"><Banner tone="warn">Your session ended, so its data was deleted. Start a new one.</Banner></div>}
          <label className="label" htmlFor="u">Username</label>
          <input id="u" className="input mb-4" autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} maxLength={40} placeholder="jsmith" autoFocus />
          <label className="label" htmlFor="e">Email</label>
          <input id="e" className="input mb-5" type="email" autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)} maxLength={254} placeholder="you@company.com" />
          {error && <div className="mb-4"><Banner tone="error">{error}</Banner></div>}
          <button className="btn-primary w-full" disabled={busy}>{busy && <Spinner />} Continue to documents</button>
          <p className="text-xs text-muted mt-4">Prototype: the email is not verified. Email sign-in codes will be added before going live.</p>
        </form>
      </div>
    </div>
  );
}
