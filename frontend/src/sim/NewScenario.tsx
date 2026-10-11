import { Plus } from "lucide-react";
import { useState } from "react";

import { api } from "../api/client";
import type { Option, Scenario, SimTemplate, Space } from "../api/types";
import { Field, Modal } from "../components/ui";
import { toast } from "../store/toast";
import { optionLabel } from "./scenario";

/** Create a scenario: a name, a template that fits the space type and the floor plan it runs on. */
export function NewScenarioDialog({ space, templates, options, onClose, onCreated }: {
  space: Space; templates: SimTemplate[]; options: Option[]; onClose: () => void; onCreated: (s: Scenario) => void;
}) {
  const fitting = templates.filter((t) => !t.space_types.length || t.space_types.includes(space.type));
  const choices = fitting.length ? fitting : templates;
  const [tpl, setTpl] = useState(choices[0]?.id ?? "");
  const [opt, setOpt] = useState(options.find((o) => o.is_baseline)?.id ?? options[0]?.id ?? "");
  const [name, setName] = useState("Busy afternoon");
  const [saving, setSaving] = useState(false);
  const template = templates.find((t) => t.id === tpl);
  const create = async () => {
    setSaving(true);
    try {
      const s = await api.post<Scenario>(`/spaces/${space.id}/scenarios`, { name: name.trim(), option_id: opt, template: tpl, config: {} });
      toast.success(`“${s.name}” is ready to run.`);
      onCreated(s);
      onClose();
    } catch (e) {
      toast.error(e);
    } finally {
      setSaving(false);
    }
  };
  return (
    <Modal title="New scenario" onClose={onClose} footer={<>
      <button type="button" className="btn" onClick={onClose}>Cancel</button>
      <button type="submit" form="new-scenario" className="btn primary" disabled={!name.trim() || !opt || !tpl || saving}>
        {saving ? <span className="spin" /> : <Plus />}Create scenario
      </button>
    </>}>
      <form id="new-scenario" className="stack" onSubmit={(e) => { e.preventDefault(); if (name.trim() && opt && tpl) void create(); }}>
        <p className="muted small">A scenario is a floor plan plus who comes, who works and how long things take. Start from a template and adjust it.</p>
        <Field label="Name" hint="For example “Saturday lunch” or “Launch party”."><input value={name} onChange={(e) => setName(e.target.value)} maxLength={120} /></Field>
        {!fitting.length && <div className="info-box small">There is no template made for this kind of space yet — pick the one closest to how it works.</div>}
        <Field label="Kind of place" hint={template?.description}>
          <select value={tpl} onChange={(e) => setTpl(e.target.value)}>{choices.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}</select>
        </Field>
        <Field label="Floor plan">
          <select value={opt} onChange={(e) => setOpt(e.target.value)}>
            {options.map((o) => <option key={o.id} value={o.id}>{optionLabel(o)}</option>)}
          </select>
        </Field>
      </form>
    </Modal>
  );
}
