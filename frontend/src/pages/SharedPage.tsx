import { Box, Clock, Map as MapIcon, MapPin, MessageSquare, Moon, RotateCw, Send, Share2, Sun, X } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { useParams } from "react-router-dom";

import { ApiError, request, type RequestOptions } from "../api/client";
import type { Comment, Evaluation, Layout, LibraryItem, Option, Twin, Vec2 } from "../api/types";
import { initials } from "../components/AppShell";
import { Logo, LogoMark, Orbi } from "../components/brand";
import { EmptyState, Field, IconButton, Loading, Section, Segmented, Tabs, useDocumentTitle, VizCard } from "../components/ui";
import { MetricsPanel } from "../editor/Panels";
import { fmtAgo, fmtDate, SPACE_TYPE_LABEL } from "../lib/format";
import { PlanCanvas } from "../plan/PlanCanvas";
import { useTheme } from "../theme/theme";
import { toast } from "../store/toast";
import { Viewer3D } from "../viewer/Viewer3D";
import "../editor/shared.css";

interface Resolved { space: { id: string; name: string; type: string }; twin_id: string | null; option_ids: string[]; permission: "view" | "comment"; expires_at: string; label: string | null }
type LoadError = { title: string; text: string; retry: boolean };

function describe(e: unknown): LoadError {
  if (e instanceof ApiError && e.status === 410) return { title: "This link has expired", text: "Shared links only work for a while. Ask the person who sent it for a fresh one.", retry: false };
  if (e instanceof ApiError && [401, 403, 404].includes(e.status)) return { title: "This link doesn't work anymore", text: "It may have been switched off by the sender, or mistyped. Ask them to share it again.", retry: false };
  if (e instanceof ApiError && e.status === 429) return { title: "Too many visits at once", text: "Please wait a minute, then try again.", retry: true };
  return { title: "We couldn't open this link", text: e instanceof Error ? e.message : "Something went wrong.", retry: true };
}

function ThemeToggle() {
  const resolved = useTheme((s) => s.resolved);
  const setMode = useTheme((s) => s.setMode);
  const next = resolved === "dark" ? "light" : "dark";
  return <IconButton icon={resolved === "dark" ? <Sun /> : <Moon />} label={`Switch to the ${next} theme`} variant="ghost" onClick={() => setMode(next)} />;
}

function TopBar({ info }: { info: Resolved | null }) {
  return (
    <header className="sh-top">
      <div className="sh-top-inner">
        <span className="sh-brand"><Logo /></span>
        {info && (
          <>
            <span className="sh-divider" aria-hidden="true" />
            <div className="sh-space">
              <b title={info.space.name}>{info.space.name}</b>
              <span>{SPACE_TYPE_LABEL[info.space.type] ?? info.space.type}</span>
            </div>
            <span className="chip holo sh-shared"><Share2 /><span>Shared with you</span></span>
          </>
        )}
        <span className="spacer" />
        <ThemeToggle />
      </div>
    </header>
  );
}

/** Client view of a share link: view-only (optionally comments), expires, never sends a user's own token. */
export default function SharedPage() {
  const { token = "" } = useParams();
  const sh: RequestOptions = useMemo(() => ({ anonymous: true, headers: { "X-Share-Token": token } }), [token]);
  const get = useCallback(<T,>(path: string) => request<T>(path, sh), [sh]);
  const [info, setInfo] = useState<Resolved | null>(null);
  const [twin, setTwin] = useState<Twin | null>(null);
  const [options, setOptions] = useState<Option[]>([]);
  const [current, setCurrent] = useState<(Option & { layout: Layout }) | null>(null);
  const [library, setLibrary] = useState<Map<string, LibraryItem> | null>(null);
  const [evaluation, setEvaluation] = useState<Evaluation | null>(null);
  const [evalFailed, setEvalFailed] = useState(false);
  const [comments, setComments] = useState<Comment[]>([]);
  const [error, setError] = useState<LoadError | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [ready, setReady] = useState(false);
  const [view, setView] = useState<"3d" | "plan">("3d");
  const [showRoutes, setShowRoutes] = useState(false);
  const [name, setName] = useState("");
  const [text, setText] = useState("");
  const [sending, setSending] = useState(false);
  const [pinning, setPinning] = useState(false);
  const [pin, setPin] = useState<Vec2 | null>(null);
  useDocumentTitle(info ? `${info.space.name} · shared` : "Shared space");

  useEffect(() => {
    let alive = true;
    setError(null);
    setReady(false);
    (async () => {
      try {
        const r = await get<Resolved>("/shared/resolve");
        if (!alive) return;
        setInfo(r);
        const lib = await get<{ items: LibraryItem[] }>("/library");
        if (!alive) return;
        setLibrary(new Map(lib.items.map((i) => [i.id, i])));
        if (r.twin_id) {
          const [t, opts] = await Promise.all([get<Twin>(`/twins/${r.twin_id}`), get<Option[]>(`/twins/${r.twin_id}/options`)]);
          if (!alive) return;
          setTwin(t);
          setOptions(opts);
          if (opts[0]) setCurrent(await get<Option & { layout: Layout }>(`/options/${opts[0].id}`));
        }
        if (alive) setReady(true);
      } catch (e) {
        if (alive) setError(describe(e));
      }
    })();
    return () => { alive = false; };
  }, [get, attempt]);

  const currentId = current?.id;
  useEffect(() => {
    if (!currentId) return;
    let alive = true;
    setEvaluation(null);
    setEvalFailed(false);
    get<Evaluation>(`/options/${currentId}/evaluation`).then((e) => alive && setEvaluation(e)).catch(() => alive && setEvalFailed(true));
    get<Comment[]>(`/options/${currentId}/comments`).then((c) => alive && setComments(c)).catch(() => alive && setComments([]));
    return () => { alive = false; };
  }, [currentId, get]);

  const pickOption = async (id: string) => {
    if (id === currentId) return;
    try {
      setCurrent(await get<Option & { layout: Layout }>(`/options/${id}`));
      setPin(null);
    } catch (e) { toast.error(e); }
  };
  const send = async () => {
    if (!current || !text.trim()) return;
    setSending(true);
    try {
      const c = await request<Comment>(`/options/${current.id}/comments`, {
        ...sh, method: "POST", body: { body: text.trim(), guest_name: name.trim() || "Guest", anchor: pin ? { x: pin[0], y: pin[1] } : null },
      });
      setComments([...comments, c]);
      setText("");
      setPin(null);
      toast.success("Thanks! Your comment was sent.");
    } catch (e) { toast.error(e); } finally { setSending(false); }
  };

  if (error) {
    return (
      <div className="sh-app">
        <TopBar info={null} />
        <main className="sh-error">
          <div className="card sh-error-card">
            <Orbi mood="sad" size={104} />
            <h1>{error.title}</h1>
            <p className="muted">{error.text}</p>
            {error.retry && <button type="button" className="btn" onClick={() => setAttempt((a) => a + 1)}><RotateCw />Try again</button>}
          </div>
        </main>
      </div>
    );
  }
  if (!info || !ready) {
    return (
      <div className="sh-app">
        <TopBar info={info} />
        <Loading what="Opening the shared space" />
      </div>
    );
  }

  const canComment = info.permission === "comment";
  const pending: Comment[] = pin ? [{ id: "pending", option_id: current?.id ?? "", user_id: null, guest_name: name || "You", body: text || "Your comment",
    anchor: { x: pin[0], y: pin[1] }, resolved: false, created_at: new Date().toISOString(), author: name || "You" }] : [];
  const startPin = () => {
    setView("plan");
    setPinning(true);
  };

  return (
    <div className="sh-app">
      <TopBar info={info} />
      <main className="page sh-page">
        {!current ? (
          <div className="card">
            <EmptyState art="twin" title="Nothing to show yet">The sender hasn't published a layout in this space yet. Check back soon!</EmptyState>
          </div>
        ) : (
          <>
            <div className="sh-bar">
              {options.length > 1 && (options.length <= 4
                ? <Tabs value={current.id} onChange={pickOption} tabs={options.map((o) => ({ id: o.id, label: o.name }))} />
                : (
                  <select value={current.id} onChange={(e) => pickOption(e.target.value)} aria-label="Layout option">
                    {options.map((o) => <option key={o.id} value={o.id}>{o.name}</option>)}
                  </select>
                ))}
              <Segmented label="View" value={view} onChange={(v) => { setView(v); if (v === "3d") setPinning(false); }}
                options={[{ id: "3d", label: "3D", icon: <Box /> }, { id: "plan", label: "Plan", icon: <MapIcon /> }]} />
              <span className="spacer" />
              <span className="sh-expiry"><Clock />{canComment ? "You can view and comment" : "View only"} · until {fmtDate(info.expires_at)}</span>
            </div>
            <div className="split-main sh-split">
              <VizCard className="sh-viewer" hud={{
                tl: <span className="chip">{current.name}</span>,
                tr: pinning ? (
                  <span className="chip holo sh-pinchip"><MapPin />Click the plan where your comment applies
                    <button type="button" aria-label="Stop pinning" onClick={() => setPinning(false)}><X /></button></span>
                ) : undefined,
              }}>
                {view === "3d" ? (
                  <Viewer3D layout={current.layout} library={library} mode="orbit"
                    layers={{ photoreal: !!twin?.asset_urls?.splat_web, violations: false, routes: showRoutes }}
                    routes={evaluation?.metrics.routes} assets={twin ? { ...twin.assets, urls: twin.asset_urls } : undefined} />
                ) : (
                  <PlanCanvas layout={current.layout} library={library} comments={[...comments, ...pending]}
                    routes={showRoutes ? evaluation?.metrics.routes : undefined}
                    onPickPoint={pinning ? (p) => { setPin(p); setPinning(false); } : undefined} />
                )}
              </VizCard>
              <div className="stack sh-side">
                <Section title="At a glance" subtitle="Checked automatically for aisles, exits and capacity">
                  {evalFailed
                    ? <p className="small muted">The numbers for this option aren't available right now.</p>
                    : <MetricsPanel evaluation={evaluation} routesOn={showRoutes} onToggleRoutes={() => setShowRoutes((v) => !v)} />}
                </Section>
                <Section title={<><MessageSquare />Comments</>} subtitle={comments.length ? undefined : canComment ? "Be the first to share your thoughts" : "No comments yet"}>
                  {comments.length > 0 && (
                    <ul className="sh-comments">
                      {comments.map((c) => (
                        <li key={c.id} className={c.resolved ? "resolved" : undefined}>
                          <span className="avatar" aria-hidden="true">{initials(c.author || c.guest_name || "?")}</span>
                          <div className="grow">
                            <div className="sh-comment-meta">
                              <b>{c.author || c.guest_name || "Guest"}</b>
                              <span className="xsmall muted">{fmtAgo(c.created_at)}</span>
                              {c.anchor?.x !== undefined && (
                                <button type="button" className="chip sh-onplan" onClick={() => setView("plan")}><MapPin />On the plan</button>
                              )}
                            </div>
                            <p>{c.body}</p>
                          </div>
                        </li>
                      ))}
                    </ul>
                  )}
                  {canComment && (
                    <form className="sh-composer" onSubmit={(e) => { e.preventDefault(); send(); }}>
                      <Field label="Your name"><input value={name} onChange={(e) => setName(e.target.value)} placeholder="So the team knows who wrote" autoComplete="name" /></Field>
                      <Field label="Comment"><textarea value={text} onChange={(e) => setText(e.target.value)} placeholder="What do you like, or what should change?" rows={3} /></Field>
                      <div className="sh-composer-row">
                        {pin
                          ? <span className="chip holo"><MapPin />Pinned on the plan<button type="button" className="sh-chip-x" aria-label="Remove the pin" onClick={() => setPin(null)}><X /></button></span>
                          : <button type="button" className="btn ghost sm" onClick={startPin}><MapPin />Pin to the plan</button>}
                        <span className="spacer" />
                        <button type="submit" className="btn primary sm" disabled={!text.trim() || sending}>{sending ? <span className="spin" /> : <Send />}Send</button>
                      </div>
                    </form>
                  )}
                </Section>
              </div>
            </div>
          </>
        )}
        <footer className="sh-foot"><LogoMark size={18} />Made with Spatial Twin · turn any room into a living 3D twin</footer>
      </main>
    </div>
  );
}

