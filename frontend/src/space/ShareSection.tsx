import { Check, ExternalLink, Eye, Link2, MessageSquare } from "lucide-react";
import { useState } from "react";

import { api } from "../api/client";
import type { Option, ShareLink, Space, Twin } from "../api/types";
import { Chip, Confirm, CopyField, ErrorBox, Field, QrCode, Section, Segmented } from "../components/ui";
import { fmtDate, parseApiDate, plural } from "../lib/format";
import { useAsync } from "../lib/hooks";
import { toast } from "../store/toast";

const EXPIRY = [
  { hours: 24, label: "1 day" },
  { hours: 168, label: "7 days" },
  { hours: 720, label: "30 days" },
  { hours: 2160, label: "90 days" },
];

function linkState(l: ShareLink, now = Date.now()): { label: string; tone: "ok" | "err" | "default" } {
  if (l.revoked_at) return { label: "Revoked", tone: "err" };
  const exp = parseApiDate(l.expires_at);
  if (exp && exp.getTime() < now) return { label: "Expired", tone: "default" };
  return { label: `Until ${fmtDate(l.expires_at)}`, tone: "ok" };
}

/** Share links for clients: pick options (none = all), expiry and permission; the new link with a QR code; revoke. */
export function ShareSection({ space, twin, options }: { space: Space; twin: Twin; options: Option[] }) {
  const links = useAsync(() => api.get<ShareLink[]>("/share-links", { space_id: space.id }), [space.id]);
  const [sel, setSel] = useState<string[]>([]);
  const [hours, setHours] = useState(168);
  const [perm, setPerm] = useState<"view" | "comment">("view");
  const [created, setCreated] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [revoking, setRevoking] = useState<ShareLink | null>(null);
  const shareable = options.filter((o) => !o.is_temporary);
  const create = async () => {
    setBusy(true);
    try {
      const l = await api.post<ShareLink>("/share-links", { space_id: space.id, twin_id: twin.id, option_ids: sel, expires_in_hours: hours, permission: perm });
      setCreated(l.url ? new URL(l.url, window.location.origin).toString() : null);
      toast.success("Share link created");
      links.reload();
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(false);
    }
  };
  const toggle = (id: string) => setSel((s) => (s.includes(id) ? s.filter((x) => x !== id) : [...s, id]));
  const active = (links.data || []).filter((l) => !l.revoked_at);
  return (
    <Section id="share" title="Share with clients" subtitle="A private link to the twin and its options — no account needed." className="share-section">
      <div className="share-form">
        <div className="field">
          <span>Options to share</span>
          <div className="cluster" role="group" aria-label="Options to share">
            {shareable.map((o) => {
              const on = sel.includes(o.id);
              return (
                <button key={o.id} type="button" className={`chip share-chip${on ? " on" : ""}`} aria-pressed={on} onClick={() => toggle(o.id)}>
                  {on && <Check />}{o.name}
                </button>
              );
            })}
          </div>
          <span className="field-hint">{sel.length ? `${plural(sel.length, "option")} selected` : "None selected: every option of this twin is shared."}</span>
        </div>
        <div className="share-row">
          <Field label="Expires after">
            <select value={hours} onChange={(e) => setHours(Number(e.target.value))}>
              {EXPIRY.map((x) => <option key={x.hours} value={x.hours}>{x.label}</option>)}
            </select>
          </Field>
          <div className="field">
            <span>Visitors can</span>
            <Segmented label="Permission" value={perm} onChange={setPerm}
              options={[{ id: "view", label: "View", icon: <Eye /> }, { id: "comment", label: "View + comment", icon: <MessageSquare /> }]} />
          </div>
          <button type="button" className="btn share-create" onClick={create} disabled={busy}>{busy ? <span className="spin" /> : <Link2 />}Create link</button>
        </div>
      </div>
      {created && (
        <div className="share-created">
          <QrCode value={created} size={112} label="QR code of the new share link" />
          <div className="stack grow" style={{ gap: 10 }}>
            <CopyField label="Your new link" value={created} />
            <a className="btn sm" href={created} target="_blank" rel="noreferrer"><ExternalLink />Open as a visitor</a>
          </div>
        </div>
      )}
      <ErrorBox error={links.error} retry={links.reload} />
      {(links.data?.length ?? 0) > 0 && (
        <div className="share-links">
          <h3>{plural(active.length, "active link")}</h3>
          <ul className="plan-list">
            {(links.data || []).map((l) => {
              const st = linkState(l);
              return (
                <li key={l.id} className="plan-row">
                  <span className="plan-icon" aria-hidden="true"><Link2 /></span>
                  <span className="plan-main">
                    <b className="mono">…{l.token_hint}</b>
                    <span className="small muted">
                      {l.permission === "comment" ? "View + comment" : "View only"} · {l.option_ids.length ? plural(l.option_ids.length, "option") : "all options"} · {plural(l.access_count, "visit")}
                    </span>
                  </span>
                  <Chip tone={st.tone}>{st.label}</Chip>
                  {!l.revoked_at && <button type="button" className="btn sm danger" onClick={() => setRevoking(l)}>Revoke</button>}
                </li>
              );
            })}
          </ul>
        </div>
      )}
      {revoking && (
        <Confirm title="Revoke share link" danger confirmLabel="Revoke" onClose={() => setRevoking(null)}
          text={<p>Visitors with the link ending in <span className="mono">…{revoking.token_hint}</span> lose access right away.</p>}
          onConfirm={async () => {
            await api.del(`/share-links/${revoking.id}`);
            toast.success("Link revoked");
            links.reload();
          }} />
      )}
    </Section>
  );
}
