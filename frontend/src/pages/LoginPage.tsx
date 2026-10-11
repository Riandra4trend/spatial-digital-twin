import { ArrowRight, ChevronDown, Eye, EyeOff, Lock, Mail, PencilRuler, Radio, ScanLine, UserRound } from "lucide-react";
import { useRef, useState, type FormEvent } from "react";
import { Navigate, useLocation, useNavigate } from "react-router-dom";

import { api, ApiError } from "../api/client";
import type { Role } from "../api/types";
import { Logo, Orbi, TwinScene } from "../components/brand";
import { Chip, useDocumentTitle } from "../components/ui";
import { useAuth } from "../store/auth";

/** Seeded demo accounts (`python -m app.seed`); all share one password. */
const DEMO_ACCOUNTS: { role: Role; email: string; hint: string }[] = [
  { role: "admin", email: "admin@demo.local", hint: "Everything, including users and system settings" },
  { role: "manager", email: "manager@demo.local", hint: "Spaces, cameras, approvals and admin" },
  { role: "planner", email: "planner@demo.local", hint: "Captures, layouts and simulation" },
  { role: "designer", email: "designer@demo.local", hint: "Layout options and comments" },
  { role: "technician", email: "tech@demo.local", hint: "Captures and cameras" },
  { role: "approver", email: "approver@demo.local", hint: "Reviews and approvals" },
  { role: "viewer", email: "viewer@demo.local", hint: "Look around, read-only" },
];
const DEMO_PASSWORD = "demo12345";

function loginError(e: unknown): string {
  if (e instanceof ApiError && e.status === 401) return "Wrong email or password.";
  if (e instanceof ApiError && e.status === 429) return "Too many attempts. Wait a minute, then try again.";
  return e instanceof Error ? e.message : String(e);
}

export default function LoginPage() {
  const { token, setSession, notice } = useAuth();
  const nav = useNavigate();
  const loc = useLocation();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [show, setShow] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const submitRef = useRef<HTMLButtonElement>(null);
  useDocumentTitle("Sign in");
  if (token) return <Navigate to="/" replace />;

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setErr(null);
    try {
      const r = await api.post("/auth/login", { email: email.trim(), password });
      setSession(r.access_token, r.user, r.expires_at);
      const from = (loc.state as { from?: string } | null)?.from;
      nav(from && from !== "/login" ? from : "/", { replace: true });
    } catch (e) {
      setErr(loginError(e));
    } finally {
      setBusy(false);
    }
  };

  const fillDemo = (account: (typeof DEMO_ACCOUNTS)[number]) => {
    setEmail(account.email);
    setPassword(DEMO_PASSWORD);
    setErr(null);
    submitRef.current?.focus();
  };

  return (
    <div className="login-screen">
      <section className="login-hero">
        <Logo size={34} />
        <Orbi mood="wave" size={78} className="orbi-mobile" />
        <div className="login-stage" aria-hidden="true">
          <div className="login-art">
            <TwinScene />
            <Orbi mood="wave" size={136} />
          </div>
        </div>
        <div className="login-copy">
          <h1>Turn any room into a living 3D twin.</h1>
          <p>Capture a space with a phone or a few photos, plan layouts together, and watch it come alive with your cameras.</p>
          <div className="cluster">
            <Chip icon={<ScanLine />}>Scan</Chip>
            <Chip icon={<PencilRuler />}>Plan</Chip>
            <Chip icon={<Radio />}>Go live</Chip>
          </div>
        </div>
      </section>

      <section className="login-panel">
        <form className="login-card" onSubmit={submit} aria-labelledby="login-title">
          <div>
            <h2 id="login-title">Welcome back</h2>
          </div>
          <p className="lead">Sign in to your spaces.</p>
          {notice && <div className="warn-box" role="status">{notice}</div>}
          {err && <div className="error-box" role="alert">{err}</div>}
          <label className="field">
            Email
            <span className="input-icon">
              <Mail aria-hidden="true" />
              <input type="email" autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} required autoFocus placeholder="you@company.com" />
            </span>
          </label>
          <label className="field">
            Password
            <span className="input-icon">
              <Lock aria-hidden="true" />
              <input type={show ? "text" : "password"} autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required placeholder="Your password" />
              <button type="button" className="btn ghost icon sm input-action" onClick={() => setShow(!show)} aria-label={show ? "Hide password" : "Show password"} aria-pressed={show}>
                {show ? <EyeOff /> : <Eye />}
              </button>
            </span>
          </label>
          <button ref={submitRef} className="btn primary lg" disabled={busy} type="submit">
            {busy ? <span className="spin" /> : <>Sign in<ArrowRight /></>}
          </button>
          <details className="demo-accounts">
            <summary><UserRound />Try a demo account<ChevronDown className="chev" /></summary>
            <div className="cluster">
              {DEMO_ACCOUNTS.map((a) => (
                <button key={a.role} type="button" className="chip" title={`${a.email} · ${a.hint}`} onClick={() => fillDemo(a)}>{a.role}</button>
              ))}
            </div>
            <p className="small muted" style={{ margin: "10px 0 0" }}>Fills in the form; every demo account uses the password <span className="mono">{DEMO_PASSWORD}</span>.</p>
          </details>
        </form>
        <p className="login-foot">Privacy first: people in captures are blurred, and cameras send only anonymous positions to the twin.</p>
      </section>
    </div>
  );
}
