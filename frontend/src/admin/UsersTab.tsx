import { UserPlus } from "lucide-react";
import { useState } from "react";

import { api } from "../api/client";
import type { Role, User } from "../api/types";
import { initials } from "../components/AppShell";
import { Chip, EmptyState, ErrorBox, Field, Modal, Section, Skeleton } from "../components/ui";
import { fmtAgo, fmtDate, plural } from "../lib/format";
import { useAsync } from "../lib/hooks";
import { useAuth } from "../store/auth";
import { toast } from "../store/toast";

export const ROLES: { id: Role; hint: string }[] = [
  { id: "admin", hint: "Everything, including users, API keys and model downloads." },
  { id: "manager", hint: "Spaces, cameras, approvals, audit log and API keys." },
  { id: "planner", hint: "Plans, scans and simulations." },
  { id: "designer", hint: "Layouts, reviews and exports." },
  { id: "technician", hint: "Scans and cameras." },
  { id: "approver", hint: "Comments on, votes on and approves options." },
  { id: "viewer", hint: "Read-only access." },
];

export function SkeletonRows({ rows = 4, cols = 4 }: { rows?: number; cols?: number }) {
  return (
    <div className="skeleton-rows" aria-busy="true" aria-label="Loading">
      {Array.from({ length: rows }, (_, r) => (
        <div key={r} className="skeleton-row">
          {Array.from({ length: cols }, (_, c) => <Skeleton key={c} height={14} width={c === 0 ? "70%" : "50%"} />)}
        </div>
      ))}
    </div>
  );
}

export function UsersTab() {
  const me = useAuth((s) => s.user);
  const canManage = useAuth((s) => s.can("user:manage"));
  const users = useAsync(() => api.get<User[]>("/users"), []);
  const [adding, setAdding] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);

  const update = async (u: User, body: Partial<Pick<User, "role" | "is_active">>, done: string) => {
    setBusy(u.id);
    try {
      await api.patch(`/users/${u.id}`, body);
      toast.success(done);
      users.reload();
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(null);
    }
  };

  const list = users.data ?? [];
  const active = list.filter((u) => u.is_active).length;
  return (
    <Section solid title="Users"
      subtitle={users.data ? `${plural(list.length, "person", "people")} · ${active} active. Roles decide what each person can see and change.` : "Roles decide what each person can see and change."}
      actions={canManage && <button type="button" className="btn primary" onClick={() => setAdding(true)}><UserPlus />Add user</button>}>
      <ErrorBox error={users.error} retry={users.reload} />
      {!users.data && users.loading ? <SkeletonRows rows={5} /> : users.data && !list.length ? (
        <EmptyState art="orbi" title="Nobody here yet">Add the first person to your organisation.</EmptyState>
      ) : users.data && (
        <div className="scroll-x stack-wrap">
          <table className="t admin-table stack-sm">
            <thead><tr><th>Person</th><th>Role</th><th>Last sign-in</th><th>Status</th></tr></thead>
            <tbody>
              {list.map((u) => {
                const self = u.id === me?.id;
                const editable = canManage && !self;
                return (
                  <tr key={u.id} className={u.is_active ? undefined : "inactive"}>
                    <td className="full">
                      <div className="person">
                        <span className="avatar" aria-hidden="true">{initials(u.name, u.email)}</span>
                        <div className="person-text">
                          <b>{u.name}{self && <Chip className="you-chip">you</Chip>}</b>
                          <span>{u.email}</span>
                        </div>
                      </div>
                    </td>
                    <td data-label="Role">
                      {editable ? (
                        <select aria-label={`Role of ${u.name}`} value={u.role} disabled={busy === u.id}
                          onChange={(e) => update(u, { role: e.target.value as Role }, `${u.name} is now ${e.target.value === "admin" ? "an" : "a"} ${e.target.value}.`)}>
                          {ROLES.map((r) => <option key={r.id} value={r.id}>{r.id}</option>)}
                        </select>
                      ) : <span className="role-pill">{u.role}</span>}
                    </td>
                    <td className="small muted nowrap order-last" data-label="Last sign-in" title={u.last_login_at ? fmtDate(u.last_login_at) : undefined}>
                      {u.last_login_at ? fmtAgo(u.last_login_at) : "Never"}
                    </td>
                    <td data-label="Status">
                      {editable ? (
                        <label className="switch">
                          <input type="checkbox" role="switch" checked={u.is_active} disabled={busy === u.id}
                            aria-label={`${u.name} can sign in`}
                            onChange={(e) => update(u, { is_active: e.target.checked }, e.target.checked ? `${u.name} can sign in again.` : `${u.name} is deactivated and signed out.`)} />
                          <span className="switch-track" aria-hidden="true" />
                          <span className="switch-label">{u.is_active ? "Active" : "Off"}</span>
                        </label>
                      ) : <span className={`badge ${u.is_active ? "ok" : ""}`}>{u.is_active ? "Active" : "Deactivated"}</span>}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      <p className="small muted admin-foot">Changing a role or deactivating someone signs them out everywhere.{canManage ? " You can't change your own role here." : ""}</p>
      {adding && <AddUser onClose={() => setAdding(false)} onDone={users.reload} />}
    </Section>
  );
}

function AddUser({ onClose, onDone }: { onClose: () => void; onDone: () => void }) {
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [role, setRole] = useState<Role>("planner");
  const [password, setPassword] = useState("");
  const [saving, setSaving] = useState(false);
  const valid = name.trim() && /^\S+@\S+\.\S+$/.test(email) && password.length >= 8;
  const submit = async () => {
    if (!valid) return;
    setSaving(true);
    try {
      await api.post("/users", { email: email.trim(), name: name.trim(), role, password });
      toast.success(`${name.trim()} can now sign in.`);
      onDone();
      onClose();
    } catch (e) {
      toast.error(e);
    } finally {
      setSaving(false);
    }
  };
  return (
    <Modal title="Add a person" onClose={onClose} footer={<>
      <button type="button" className="btn" onClick={onClose}>Cancel</button>
      <button type="submit" form="add-user" className="btn primary" disabled={!valid || saving}>{saving ? <span className="spin" /> : <UserPlus />}Add user</button>
    </>}>
      <form id="add-user" className="stack" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
        <Field label="Name"><input value={name} onChange={(e) => setName(e.target.value)} autoComplete="off" /></Field>
        <Field label="Email"><input type="email" value={email} onChange={(e) => setEmail(e.target.value)} autoComplete="off" /></Field>
        <Field label="Role" hint={ROLES.find((r) => r.id === role)?.hint}>
          <select value={role} onChange={(e) => setRole(e.target.value as Role)}>{ROLES.map((r) => <option key={r.id} value={r.id}>{r.id}</option>)}</select>
        </Field>
        <Field label="First password" hint="At least 8 characters. Share it with them privately.">
          <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="new-password" />
        </Field>
      </form>
    </Modal>
  );
}
