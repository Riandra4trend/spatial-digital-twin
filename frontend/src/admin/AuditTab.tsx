import { useState } from "react";

import { api } from "../api/client";
import { EmptyState, ErrorBox, Section } from "../components/ui";
import { fmtAgo, fmtDate } from "../lib/format";
import { useAsync } from "../lib/hooks";
import { SkeletonRows } from "./UsersTab";

interface AuditEntry {
  id: string;
  at: string;
  actor: string | null;
  action: string;
  target_type: string | null;
  target_id: string | null;
  space_id: string | null;
  details: Record<string, unknown> | null;
  ip: string | null;
}

const FILTERS: [string, string][] = [
  ["", "All activity"],
  ["user", "Users"],
  ["apikey", "API keys"],
  ["space", "Spaces"],
  ["scan", "Scans"],
  ["camera", "Cameras"],
  ["option", "Options & approvals"],
  ["share", "Share links"],
  ["export", "Exports"],
  ["sample", "Samples"],
  ["model", "Model downloads"],
];

/** "apikey.revoke" → "Apikey revoke"-style fallback, with friendlier words for the common verbs. */
function describe(action: string): string {
  const [area, ...rest] = action.split(".");
  const verb = rest.join(" ").replace(/_/g, " ");
  const noun: Record<string, string> = { apikey: "API key", user: "User", space: "Space", scan: "Scan", camera: "Camera", option: "Option", share: "Share link", export: "Export", twin: "Twin", sample: "Sample", model: "Model" };
  return `${noun[area] ?? area.charAt(0).toUpperCase() + area.slice(1)}${verb ? ` · ${verb}` : ""}`;
}

export function AuditTab() {
  const [action, setAction] = useState("");
  const log = useAsync(() => api.get<AuditEntry[]>("/audit", { action, limit: 500 }), [action]);
  const rows = log.data ?? [];
  return (
    <Section solid title="Audit log" subtitle="Who changed what, newest first (the last 500 entries)."
      actions={
        <select aria-label="Filter the audit log" value={action} onChange={(e) => setAction(e.target.value)}>
          {FILTERS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </select>
      }>
      <ErrorBox error={log.error} retry={log.reload} />
      {log.loading && !rows.length ? <SkeletonRows rows={6} cols={4} /> : log.data && !rows.length ? (
        <EmptyState art="orbi" title="Nothing logged yet">{action ? "No entries match this filter." : "Changes will show up here as people work."}</EmptyState>
      ) : log.data && (
        <div className={`scroll-x stack-wrap${log.loading ? " refreshing" : ""}`}>
          <table className="t admin-table stack-sm">
            <thead><tr><th>When</th><th>Who</th><th>What</th><th>Target</th><th>IP</th></tr></thead>
            <tbody>
              {rows.map((e) => (
                <tr key={e.id}>
                  <td className="small nowrap" data-label="When" title={fmtDate(e.at)}>{fmtAgo(e.at)}</td>
                  <td className="small" data-label="Who">{e.actor || "system"}</td>
                  <td className="full" data-label="What"><span className="action-label" title={e.action}>{describe(e.action)}</span></td>
                  <td className="small muted" data-label="Target">{e.target_type ? <>{e.target_type} <span className="mono">{e.target_id?.slice(0, 8)}</span></> : "–"}</td>
                  <td className="small muted mono nowrap" data-label="IP">{e.ip || "–"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Section>
  );
}
