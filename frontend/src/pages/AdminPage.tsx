import { Cpu, KeyRound, ListChecks, ScrollText, ShieldCheck, Users } from "lucide-react";
import { useLocation, useSearchParams } from "react-router-dom";

import { AuditTab } from "../admin/AuditTab";
import { JobsTab } from "../admin/JobsTab";
import { KeysTab } from "../admin/KeysTab";
import { SystemTab } from "../admin/SystemTab";
import { UsersTab } from "../admin/UsersTab";
import { PageHeader, Tabs } from "../components/ui";
import { useAuth } from "../store/auth";
import "../admin/admin.css";

type Tab = "users" | "keys" | "audit" | "jobs" | "system";
const TAB_IDS: Tab[] = ["users", "keys", "audit", "jobs", "system"];

/**
 * Administration: users, API keys, audit log, background jobs and System (the Engine room). The tab lives in the
 * URL (`/admin?tab=jobs`); `/admin#engine-room` opens System at the Engine room.
 */
export default function AdminPage() {
  const can = useAuth((s) => s.can);
  const [params, setParams] = useSearchParams();
  const { hash } = useLocation();
  const allowed = TAB_IDS.filter((t) => t !== "keys" || can("apikey:manage"));
  const asked = params.get("tab") as Tab | null;
  const tab: Tab = asked && allowed.includes(asked) ? asked : hash === "#engine-room" ? "system" : "users";
  const setTab = (t: Tab) => setParams((prev) => {
    const next = new URLSearchParams(prev);
    next.set("tab", t);
    return next;
  }, { replace: true });

  return (
    <div className="page admin-page">
      <PageHeader title="Administration" icon={<ShieldCheck />}
        subtitle="People, API keys, activity, background jobs and the engine room." />
      <div className="tab-row">
        <Tabs value={tab} onChange={setTab} tabs={[
          { id: "users", label: "Users", icon: <Users /> },
          ...(can("apikey:manage") ? [{ id: "keys" as Tab, label: "API keys", icon: <KeyRound /> }] : []),
          { id: "audit", label: "Audit log", icon: <ScrollText /> },
          { id: "jobs", label: "Jobs", icon: <ListChecks /> },
          { id: "system", label: "System", icon: <Cpu /> },
        ]} />
      </div>
      <div className="admin-panel" role="tabpanel" key={tab}>
        {tab === "users" && <UsersTab />}
        {tab === "keys" && <KeysTab />}
        {tab === "audit" && <AuditTab />}
        {tab === "jobs" && <JobsTab />}
        {tab === "system" && <SystemTab />}
      </div>
    </div>
  );
}
