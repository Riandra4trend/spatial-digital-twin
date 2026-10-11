import {
  Accessibility,
  Armchair,
  CircleAlert,
  CircleCheck,
  DoorOpen,
  Eye,
  Info,
  LandPlot,
  MessageSquare,
  PencilLine,
  RotateCcw,
  Route,
  Send,
  ThumbsDown,
  ThumbsUp,
  TriangleAlert,
  Users,
  X,
} from "lucide-react";
import { useState } from "react";

import { api } from "../api/client";
import type { Comment, Evaluation, Layout, Option, OptionVersion, Violation } from "../api/types";
import { initials } from "../components/AppShell";
import { Orbi } from "../components/brand";
import { Confirm, ErrorBox, Progress, Skeleton, StatTile, StatusBadge } from "../components/ui";
import { fmtAgo, fmtArea, fmtNum, fmtPct, plural, RULE_LABEL } from "../lib/format";
import { useAsync } from "../lib/hooks";
import { useAuth } from "../store/auth";
import { useEditor } from "../store/editor";
import { toast } from "../store/toast";
import { groupViolations, issueSummary, sentence } from "./editorModel";
import "./panels.css";

const cx = (...parts: (string | false | null | undefined)[]) => parts.filter(Boolean).join(" ");

/** Placeholder rows while a panel's data loads. */
export function PanelSkeleton({ rows = 4 }: { rows?: number }) {
  return (
    <div className="col" aria-busy="true" aria-label="Loading">
      {Array.from({ length: rows }, (_, i) => <Skeleton key={i} height={i === 0 ? 52 : 18} width={i === 0 ? "100%" : `${90 - i * 12}%`} radius={i === 0 ? 14 : 8} />)}
    </div>
  );
}

const SEVERITY_ICON = { error: CircleAlert, warning: TriangleAlert, info: Info } as const;

export function IssuesPanel({ evaluation }: { evaluation: Evaluation | null }) {
  const select = useEditor((s) => s.select);
  const setFocus = useEditor((s) => s.setFocus);
  const setHighlight = useEditor((s) => s.setHighlight);
  if (!evaluation) return <PanelSkeleton rows={4} />;
  const v = evaluation.violations;
  if (!v.length) {
    return (
      <div className="ed-allclear">
        <Orbi mood="happy" size={76} />
        <b>All clear!</b>
        <span className="small muted">Aisles, doors, fire exits, wheelchair routes and capacity all pass.</span>
      </div>
    );
  }
  const s = issueSummary(evaluation.metrics.violations);
  const notes = v.filter((x) => x.severity === "info").length;
  const show = (x: Violation) => {
    select(x.element_ids.filter(Boolean).slice(0, 2));
    setHighlight(x.element_ids);
    if (x.location) setFocus([x.location[0], x.location[1]]);
  };
  return (
    <div className="ed-issue-list">
      <div className="cluster">
        {s?.parts.map((p) => <span key={p.tone} className={`chip ${p.tone}`}>{p.tone === "err" ? <CircleAlert /> : <TriangleAlert />}{p.text}</span>)}
        {notes > 0 && <span className="chip info"><Info />{plural(notes, "note")}</span>}
      </div>
      <p className="small muted">Click an issue to find it on the plan.</p>
      {groupViolations(v).map(([rule, items]) => (
        <section key={rule} className="ed-issue-group">
          <div className="panel-title">{RULE_LABEL[rule] || sentence(rule)}<span className="badge">{items.length}</span></div>
          {items.slice(0, 50).map((x) => {
            const Icon = SEVERITY_ICON[x.severity] ?? Info;
            return (
              <button key={x.id} type="button" className={`viol ${x.severity} ed-viol`} onClick={() => show(x)}>
                <Icon />
                <span className="grow">{x.message}</span>
              </button>
            );
          })}
          {items.length > 50 && <span className="small muted">and {items.length - 50} more</span>}
        </section>
      ))}
    </div>
  );
}

export function MetricsPanel({ evaluation, routesOn, onToggleRoutes }: {
  evaluation: Evaluation | null;
  /** Whether walking routes are drawn; with `onToggleRoutes` a "Show on plan" switch appears. */
  routesOn?: boolean;
  onToggleRoutes?: () => void;
}) {
  if (!evaluation) return <PanelSkeleton rows={5} />;
  const m = evaluation.metrics;
  const categories = Object.entries(m.counts.by_category).filter(([, n]) => n > 0).sort((a, b) => b[1] - a[1]);
  const access = Object.values(m.accessibility).find((a) => a.reachable_share !== undefined);
  const capHint = `${plural(m.capacity.seats, "seat")}${m.capacity.standing ? ` + ${m.capacity.standing} standing` : ""}${m.code_capacity ? ` · code limit ≈ ${m.code_capacity}` : ""}`;
  return (
    <div className="ed-metrics">
      <div className="ed-stats">
        <StatTile tone="sunset" icon={<Users />} label="Capacity" value={m.capacity.total} unit="people" hint={capHint} />
        <StatTile tone="holo" icon={<LandPlot />} label="Free floor" value={fmtNum(m.free_area_m2, 1)} unit="m²"
          hint={`of ${fmtArea(m.floor_area_m2)}${m.m2_per_seat ? ` · ${fmtNum(m.m2_per_seat, 1)} m² per seat` : ""}`} />
      </div>

      <section className="ed-msec">
        <div className="ed-msec-head">
          <span className="panel-title"><Route />Walking distances</span>
          {onToggleRoutes && (
            <label className="ed-mini-switch">
              <input type="checkbox" role="switch" className="ed-toggle" checked={!!routesOn} onChange={onToggleRoutes} />Show
            </label>
          )}
        </div>
        {m.routes.length ? (
          <ul className="ed-mlist">
            {m.routes.map((r) => (
              <li key={r.id}>
                <span className="grow">{r.name}</span>
                {r.mean !== null
                  ? <span className="num">{fmtNum(r.mean)} m{r.max !== null && <span className="muted"> · max {fmtNum(r.max)}</span>}</span>
                  : <span className="badge warn">{sentence(r.status)}</span>}
              </li>
            ))}
          </ul>
        ) : (
          <p className="small muted">Mark an entrance, kitchen or stage with the Key point tool to measure walking routes.</p>
        )}
      </section>

      {m.sightlines.length > 0 && (
        <section className="ed-msec">
          <span className="panel-title"><Eye />Sightlines</span>
          {m.sightlines.map((s) => (
            <Progress key={s.target_id} value={s.share ?? 0} label={`${s.share !== null ? fmtPct(s.share) : "–"} of ${plural(s.seats, "seat")} can see the ${s.target.toLowerCase()}`} />
          ))}
        </section>
      )}

      {m.egress.length > 0 && (
        <section className="ed-msec">
          <span className="panel-title"><DoorOpen />Evacuation</span>
          <ul className="ed-mlist">
            {m.egress.map((e, i) => (
              <li key={i}>
                <span className="grow">{plural(e.occupants, "person", "people")}</span>
                <span className="num">≈ {Math.round(e.evacuation_s)} s</span>
                {e.trapped ? <span className="badge err">{e.trapped} trapped</span> : null}
              </li>
            ))}
          </ul>
        </section>
      )}

      {access?.reachable_share !== undefined && (
        <section className="ed-msec">
          <span className="panel-title"><Accessibility />Wheelchair access</span>
          <Progress value={access.reachable_share} label={`${fmtPct(access.reachable_share)} of the seating can be reached by wheelchair`} />
        </section>
      )}

      {categories.length > 0 && (
        <section className="ed-msec">
          <span className="panel-title"><Armchair />Furniture</span>
          <div className="cluster">
            {categories.map(([k, n]) => <span key={k} className="chip ed-count">{sentence(k)}<b className="num">{n}</b></span>)}
          </div>
        </section>
      )}
    </div>
  );
}

export function VersionsPanel({ option, dirty, canRestore, onRestored }: {
  option: Option; dirty: boolean; canRestore: boolean; onRestored: (o: Option & { layout: Layout }) => void;
}) {
  const versions = useAsync(() => api.get<OptionVersion[]>(`/options/${option.id}/versions`), [option.id, option.version]);
  const [confirm, setConfirm] = useState<number | null>(null);
  const restore = async (v: number) => {
    const o = await api.post<Option & { layout: Layout }>(`/options/${option.id}/versions/${v}/restore`);
    onRestored(o);
    toast.success(`Restored version ${v}`);
  };
  if (versions.loading && !versions.data) return <PanelSkeleton rows={4} />;
  return (
    <div className="ed-history">
      <ErrorBox error={versions.error} retry={versions.reload} />
      {versions.data && versions.data.length === 0 && <p className="small muted">No saved versions yet. Each save adds one here.</p>}
      <ol className="ed-timeline">
        {(versions.data || []).map((v) => {
          const current = v.version === option.version;
          return (
            <li key={v.id} className={cx(current && "current")}>
              <span className="ed-tl-dot" aria-hidden="true" />
              <div className="grow">
                <div className="ed-tl-title"><b>Version {v.version}</b>{current && <span className="badge info">current</span>}</div>
                <div className="small">{v.message || "Saved"}</div>
                <div className="xsmall muted">{fmtAgo(v.created_at)}</div>
              </div>
              {!current && canRestore && (
                <button type="button" className="btn ghost sm" onClick={() => (dirty ? setConfirm(v.version) : restore(v.version).catch(toast.error))}>
                  <RotateCcw />Restore
                </button>
              )}
            </li>
          );
        })}
      </ol>
      {confirm !== null && (
        <Confirm title={`Restore version ${confirm}?`} text="Your unsaved changes will be discarded." danger confirmLabel="Restore"
          onClose={() => setConfirm(null)} onConfirm={() => restore(confirm)} />
      )}
    </div>
  );
}

interface Votes { up: number; down: number; mine: number }
interface Decision { decision: string; note: string | null; version: number; by: string | null; at: string }

export function CollabPanel({ option, onStatus }: { option: Option; onStatus: (s: Option["status"]) => void }) {
  const can = useAuth((s) => s.can);
  const comments = useAsync(() => api.get<Comment[]>(`/options/${option.id}/comments`), [option.id]);
  const votes = useAsync(() => api.get<Votes>(`/options/${option.id}/votes`), [option.id]);
  const decisions = useAsync(() => api.get<Decision[]>(`/options/${option.id}/decisions`), [option.id]);
  const [text, setText] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const post = async () => {
    if (!text.trim()) return;
    setBusy("comment");
    try {
      await api.post(`/options/${option.id}/comments`, { body: text.trim() });
      setText("");
      comments.reload();
    } catch (e) { toast.error(e); } finally { setBusy(null); }
  };
  const decide = async (decision: "approved" | "changes_requested" | "rejected") => {
    setBusy(decision);
    try {
      const r = await api.post<{ status: Option["status"] }>(`/options/${option.id}/decision`, { decision, note: note || null });
      onStatus(r.status);
      decisions.reload();
      setNote("");
      toast.success(decision === "approved" ? "Approved — this option is now locked" : decision === "rejected" ? "Option rejected" : "Changes requested");
    } catch (e) { toast.error(e); } finally { setBusy(null); }
  };
  const vote = (value: number) => {
    if (!votes.data) return;
    api.post<Votes>(`/options/${option.id}/vote`, { value: votes.data.mine === value ? 0 : value }).then(votes.setData).catch(toast.error);
  };
  const list = comments.data || [];
  const open = list.filter((c) => !c.resolved).length;
  return (
    <div className="ed-collab">
      <section className="ed-collab-head">
        <div className="ed-tl-title"><span className="panel-title grow">Status</span><StatusBadge status={option.status} /></div>
        {can("option:vote") && votes.data && (
          <div className="ed-votes" role="group" aria-label="Vote on this option">
            <button type="button" className={cx("btn sm", votes.data.mine === 1 && "active")} aria-pressed={votes.data.mine === 1} onClick={() => vote(1)}
              aria-label={`Like (${votes.data.up})`}><ThumbsUp /><span className="num">{votes.data.up}</span></button>
            <button type="button" className={cx("btn sm", votes.data.mine === -1 && "active")} aria-pressed={votes.data.mine === -1} onClick={() => vote(-1)}
              aria-label={`Dislike (${votes.data.down})`}><ThumbsDown /><span className="num">{votes.data.down}</span></button>
          </div>
        )}
      </section>

      {can("option:approve") && !option.is_temporary && (
        <section className="ed-decide">
          <span className="panel-title">Your decision</span>
          <input value={note} onChange={(e) => setNote(e.target.value)} placeholder="Add a note (optional)" aria-label="Decision note" />
          <div className="ed-decide-actions">
            <button type="button" className="btn sm primary" disabled={!!busy} onClick={() => decide("approved")}><CircleCheck />Approve</button>
            <button type="button" className="btn sm" disabled={!!busy} onClick={() => decide("changes_requested")}><PencilLine />Request changes</button>
            <button type="button" className="btn sm danger" disabled={!!busy} onClick={() => decide("rejected")}><X />Reject</button>
          </div>
        </section>
      )}

      {(decisions.data || []).length > 0 && (
        <ul className="ed-decisions">
          {(decisions.data || []).slice(0, 3).map((d, i) => (
            <li key={i}>
              <StatusBadge status={d.decision} />
              <span className="small grow">{d.by || "Someone"} · v{d.version}{d.note ? ` — ${d.note}` : ""}</span>
              <span className="xsmall muted">{fmtAgo(d.at)}</span>
            </li>
          ))}
        </ul>
      )}

      <section className="ed-comments">
        <div className="panel-title"><MessageSquare />Comments{list.length > 0 && <span className="badge">{open ? `${open} open` : "all resolved"}</span>}</div>
        <ErrorBox error={comments.error} retry={comments.reload} />
        {comments.loading && !comments.data && <PanelSkeleton rows={2} />}
        {comments.data && list.length === 0 && <p className="small muted">No comments yet. Start the conversation!</p>}
        {list.map((c) => (
          <article key={c.id} className={cx("ed-comment", c.resolved && "resolved")}>
            <span className="avatar" aria-hidden="true">{initials(c.author || c.guest_name || "?")}</span>
            <div className="grow">
              <div className="ed-comment-meta">
                <b>{c.author || c.guest_name || "Someone"}</b>
                <span className="xsmall muted">{fmtAgo(c.created_at)}</span>
                {c.resolved && <span className="badge ok">resolved</span>}
              </div>
              <p>{c.body}</p>
              {can("option:comment") && (
                <button type="button" className="btn ghost sm ed-resolve" onClick={() => api.patch(`/comments/${c.id}`, { resolved: !c.resolved }).then(comments.reload).catch(toast.error)}>
                  {c.resolved ? <><RotateCcw />Reopen</> : <><CircleCheck />Resolve</>}
                </button>
              )}
            </div>
          </article>
        ))}
        {can("option:comment") && (
          <form className="ed-composer" onSubmit={(e) => { e.preventDefault(); post(); }}>
            <textarea value={text} onChange={(e) => setText(e.target.value)} placeholder="Add a comment for the team" aria-label="New comment" rows={3} />
            <button type="submit" className="btn sm" disabled={!text.trim() || busy === "comment"}>
              {busy === "comment" ? <span className="spin" /> : <Send />}Comment
            </button>
          </form>
        )}
      </section>
    </div>
  );
}

/** One-line metrics summary (reports, tooltips). */
export function fmtMetricLine(e: Evaluation | null): string {
  if (!e) return "";
  return `${e.metrics.capacity.total} capacity · ${fmtArea(e.metrics.free_area_m2)} free · ${plural(e.metrics.violations.errors, "issue")}`;
}
