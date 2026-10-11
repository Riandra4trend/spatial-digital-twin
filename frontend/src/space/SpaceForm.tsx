import { Check } from "lucide-react";
import { useState } from "react";
import { useNavigate } from "react-router-dom";

import { api } from "../api/client";
import { SPACE_TYPES, type Space, type SpaceType } from "../api/types";
import { SPACE_TYPE_ICON } from "../components/icons";
import { Field, Modal } from "../components/ui";
import { SPACE_TYPE_LABEL } from "../lib/format";
import { toast } from "../store/toast";

/** Create or edit a space: name, a visual type picker, address, and the rarely needed settings tucked away. */
export function SpaceForm({ space, onClose, onSaved }: { space?: Space; onClose: () => void; onSaved: (s: Space) => void }) {
  const nav = useNavigate();
  const [name, setName] = useState(space?.name || "");
  const [type, setType] = useState<SpaceType>(space?.type || "cafe");
  const [address, setAddress] = useState(space?.address || "");
  const [privateHome, setPrivateHome] = useState(space?.is_private_home || false);
  const [prd1, setPrd1] = useState(space?.prd1_site_id || "");
  const [busy, setBusy] = useState(false);
  const [touched, setTouched] = useState(false);
  const save = async () => {
    setTouched(true);
    if (!name.trim()) return;
    setBusy(true);
    try {
      const body = { name: name.trim(), type, address: address.trim() || null, is_private_home: privateHome, prd1_site_id: prd1.trim() || null };
      const s = space ? await api.patch<Space>(`/spaces/${space.id}`, body) : await api.post<Space>("/spaces", body);
      onSaved(s);
      onClose();
      if (space) toast.success("Space updated");
      else nav(`/spaces/${s.id}`);
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(false);
    }
  };
  return (
    <Modal title={space ? "Edit space" : "New space"} onClose={onClose} footer={<>
      <button type="button" className="btn" onClick={onClose}>Cancel</button>
      <button type="button" className="btn primary" onClick={save} disabled={busy}>{busy && <span className="spin" />}{space ? "Save changes" : "Create space"}</button>
    </>}>
      <form className="stack space-form" onSubmit={(e) => {
        e.preventDefault();
        void save();
      }}>
        <Field label="Name" hint={touched && !name.trim() ? <span className="text-err">Give the space a name</span> : undefined}>
          <input value={name} onChange={(e) => setName(e.target.value)} autoFocus placeholder="e.g. Kopi Senja – Kemang" aria-invalid={touched && !name.trim() ? true : undefined} />
        </Field>
        <fieldset className="type-picker">
          <legend>What kind of space?</legend>
          <div className="type-grid">
            {SPACE_TYPES.map((t) => {
              const Icon = SPACE_TYPE_ICON[t];
              return (
                <label key={t} className={`type-option${type === t ? " on" : ""}`}>
                  <input type="radio" name="space-type" value={t} checked={type === t} onChange={() => setType(t)} className="visually-hidden" />
                  <Icon aria-hidden="true" />
                  <span>{SPACE_TYPE_LABEL[t]}</span>
                  {type === t && <Check className="type-check" aria-hidden="true" />}
                </label>
              );
            })}
          </div>
        </fieldset>
        <Field label="Address" hint="Optional"><input value={address} onChange={(e) => setAddress(e.target.value)} placeholder="Street, city" /></Field>
        <details className="space-form-more" open={!!(space?.prd1_site_id || space?.is_private_home) || undefined}>
          <summary>More settings</summary>
          <div className="stack" style={{ gap: 12, marginTop: 12 }}>
            <Field label="PRD 1 site id" hint="Only for the PRD 1 people-counting feed.">
              <input value={prd1} onChange={(e) => setPrd1(e.target.value)} />
            </Field>
            <label className="row small">
              <input type="checkbox" checked={privateHome} onChange={(e) => setPrivateHome(e.target.checked)} />
              Private home — keep its scans away from the Gemini free tier
            </label>
          </div>
        </details>
        <button type="submit" hidden aria-hidden="true" tabIndex={-1} />
      </form>
    </Modal>
  );
}
