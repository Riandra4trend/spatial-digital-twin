import { KeyRound, Plus, ShieldOff } from "lucide-react";
import { useState } from "react";

import { api } from "../api/client";
import type { Space } from "../api/types";
import { Confirm, CopyField, EmptyState, ErrorBox, Field, Section } from "../components/ui";
import { fmtAgo, fmtDate } from "../lib/format";
import { useAsync } from "../lib/hooks";
import { toast } from "../store/toast";
import { SkeletonRows } from "./UsersTab";

interface ApiKey {
  id: string;
  name: string;
  prefix: string;
  scopes: string[];
  space_id: string | null;
  created_at: string;
  last_used_at: string | null;
  revoked_at: string | null;
  key?: string | null;
}

const SCOPES: { id: string; label: string; hint: string }[] = [
  { id: "live:ingest", label: "Live positions", hint: "Send people positions from PRD 1 or another tracker." },
  { id: "read", label: "Read", hint: "Read spaces, twins and layouts." },
  { id: "write", label: "Write", hint: "Change spaces and layouts." },
  { id: "zones:sync", label: "Zone sync", hint: "Keep zones in sync with PRD 1." },
];

export function KeysTab() {
  const keys = useAsync(() => api.get<ApiKey[]>("/api-keys"), []);
  const spaces = useAsync(() => api.get<Space[]>("/spaces"), []);
  const [name, setName] = useState("PRD 1 live feed");
  const [scopes, setScopes] = useState<string[]>(["live:ingest"]);
  const [space, setSpace] = useState("");
  const [created, setCreated] = useState<ApiKey | null>(null);
  const [saving, setSaving] = useState(false);
  const [revoking, setRevoking] = useState<ApiKey | null>(null);
  const spaceName = (id: string | null) => (id ? spaces.data?.find((s) => s.id === id)?.name ?? "one space" : "All spaces");

  const toggle = (s: string) => setScopes((cur) => (cur.includes(s) ? cur.filter((x) => x !== s) : [...cur, s]));
  const create = async () => {
    setSaving(true);
    try {
      const k = await api.post<ApiKey>("/api-keys", { name: name.trim(), scopes, space_id: space || null });
      setCreated(k);
      keys.reload();
    } catch (e) {
      toast.error(e);
    } finally {
      setSaving(false);
    }
  };

  const list = keys.data ?? [];
  return (
    <div className="stack">
      <Section title="Create an API key" subtitle="Keys let other systems — like the PRD 1 people counter — talk to this server. Give each system its own key.">
        <form className="key-form" onSubmit={(e) => { e.preventDefault(); if (name.trim() && scopes.length) void create(); }}>
          <Field label="Name"><input value={name} onChange={(e) => setName(e.target.value)} maxLength={120} /></Field>
          <Field label="Limit to a space">
            <select value={space} onChange={(e) => setSpace(e.target.value)}>
              <option value="">All spaces</option>
              {(spaces.data ?? []).map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
            </select>
          </Field>
          <fieldset className="scope-picker">
            <legend>What it may do</legend>
            <div className="scope-pills">
              {SCOPES.map((s) => (
                <label key={s.id} className={`scope-pill${scopes.includes(s.id) ? " on" : ""}`} title={s.hint}>
                  <input type="checkbox" checked={scopes.includes(s.id)} onChange={() => toggle(s.id)} />
                  <span><b>{s.label}</b><small>{s.hint}</small></span>
                </label>
              ))}
            </div>
          </fieldset>
          <div>
            <button type="submit" className="btn primary" disabled={!name.trim() || !scopes.length || saving}>
              {saving ? <span className="spin" /> : <Plus />}Create key
            </button>
          </div>
        </form>
        {created?.key && (
          <div className="ok-box key-created" role="status">
            <b><KeyRound />“{created.name}” is ready. Copy it now — it won't be shown again.</b>
            <CopyField value={created.key} label="Your new API key" />
          </div>
        )}
      </Section>

      <Section solid title="Keys" subtitle="Revoked keys stop working immediately.">
        <ErrorBox error={keys.error} retry={keys.reload} />
        {!keys.data && keys.loading ? <SkeletonRows rows={3} cols={5} /> : keys.data && !list.length ? (
          <EmptyState art="orbi" title="No API keys yet">Create one above when another system needs to connect.</EmptyState>
        ) : keys.data && (
          <div className="scroll-x stack-wrap">
            <table className="t admin-table stack-sm">
              <thead><tr><th>Name</th><th>Key</th><th>Can</th><th>Space</th><th>Last used</th><th /></tr></thead>
              <tbody>
                {list.map((k) => (
                  <tr key={k.id} className={k.revoked_at ? "inactive" : undefined}>
                    <td className="full"><b>{k.name}</b><div className="small muted" title={fmtDate(k.created_at)}>created {fmtAgo(k.created_at)}</div></td>
                    <td className="mono small nowrap" data-label="Key">sdt_{k.prefix}_…</td>
                    <td className="full" data-label="Can"><div className="cluster tight">{k.scopes.map((s) => <span key={s} className="badge">{SCOPES.find((x) => x.id === s)?.label ?? s}</span>)}</div></td>
                    <td className="small" data-label="Space">{spaceName(k.space_id)}</td>
                    <td className="small muted nowrap" data-label="Last used">{k.last_used_at ? fmtAgo(k.last_used_at) : "Never"}</td>
                    <td className="right">
                      {k.revoked_at ? <span className="badge" title={fmtDate(k.revoked_at)}>revoked</span>
                        : <button type="button" className="btn sm danger" onClick={() => setRevoking(k)}><ShieldOff />Revoke</button>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Section>
      {revoking && (
        <Confirm danger title="Revoke this key?" confirmLabel="Revoke key" onClose={() => setRevoking(null)}
          text={<>Anything still using “{revoking.name}” (<span className="mono">sdt_{revoking.prefix}_…</span>) stops working right away. This cannot be undone.</>}
          onConfirm={async () => {
            await api.del(`/api-keys/${revoking.id}`);
            toast.success(`“${revoking.name}” is revoked.`);
            keys.reload();
          }} />
      )}
    </div>
  );
}
