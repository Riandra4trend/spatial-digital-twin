import { ShieldCheck } from "lucide-react";
import { useState } from "react";

import { camerasApi, isStreamSource, type CameraFull, type CameraPatch, type CameraRole } from "../api/cameras";
import { Field, Modal, Segmented } from "../components/ui";
import { toast } from "../store/toast";
import { checkStreamUrl } from "./model";

const ROLES: { id: CameraRole; label: string }[] = [
  { id: "customer", label: "Customers" },
  { id: "employee", label: "Staff" },
  { id: "unknown", label: "Not sure" },
];

/** Name, stream address and detection settings of one camera (PATCH /cameras/{id}; only changed fields are sent). */
export function CameraSettings({ camera, privateHome, onClose, onSaved }: {
  camera: CameraFull; privateHome?: boolean; onClose: () => void; onSaved: (camera: CameraFull) => void;
}) {
  const st = camera.stream?.settings ?? {};
  const streams = isStreamSource(camera.source);
  const [name, setName] = useState(camera.name);
  const [url, setUrl] = useState("");
  const [externalId, setExternalId] = useState(camera.external_id ?? "");
  const [fps, setFps] = useState(st.fps_target ?? 4);
  const [conf, setConf] = useState(st.conf_threshold ?? 0.45);
  const [role, setRole] = useState<CameraRole>(st.default_role ?? "customer");
  const [blur, setBlur] = useState(privateHome ? true : st.privacy_blur ?? true);
  const [loop, setLoop] = useState(st.loop ?? true);
  const [maxPeople, setMaxPeople] = useState(st.max_people ?? 200);
  const [busy, setBusy] = useState(false);
  const urlProblem = url.trim() ? checkStreamUrl(url) : null;

  const save = async () => {
    const patch: CameraPatch = {};
    if (name.trim() && name.trim() !== camera.name) patch.name = name.trim();
    if (camera.source === "rtsp" && url.trim()) patch.rtsp_url = url.trim();
    if (camera.source === "prd1" && externalId.trim() !== (camera.external_id ?? "")) patch.external_id = externalId.trim() || null;
    if (streams) {
      const s: NonNullable<CameraPatch["settings"]> = {};
      if (fps !== (st.fps_target ?? 4)) s.fps_target = fps;
      if (Math.abs(conf - (st.conf_threshold ?? 0.45)) > 1e-6) s.conf_threshold = Math.round(conf * 100) / 100;
      if (role !== (st.default_role ?? "customer")) s.default_role = role;
      if (!privateHome && blur !== (st.privacy_blur ?? true)) s.privacy_blur = blur;
      if (camera.source === "file" && loop !== (st.loop ?? true)) s.loop = loop;
      if (maxPeople !== (st.max_people ?? 200)) s.max_people = maxPeople;
      if (Object.keys(s).length) patch.settings = s;
    }
    if (!Object.keys(patch).length) {
      onClose();
      return;
    }
    setBusy(true);
    try {
      const updated = await camerasApi.update(camera.id, patch);
      toast.success(`Saved “${updated.name}”`);
      onSaved(updated);
      onClose();
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal title="Camera settings" onClose={onClose} footer={<>
      <button type="button" className="btn" onClick={onClose}>Cancel</button>
      <button type="button" className="btn primary" disabled={busy || !name.trim() || !!urlProblem} onClick={save}>{busy && <span className="spin" />}Save</button>
    </>}>
      <form className="stack settings-form" onSubmit={(e) => { e.preventDefault(); save(); }}>
        <Field label="Name"><input value={name} maxLength={200} onChange={(e) => setName(e.target.value)} /></Field>
        {camera.source === "rtsp" && (
          <Field label="Stream address" hint={camera.url_masked ? <>Now <span className="mono">{camera.url_masked}</span> — leave empty to keep it.</> : undefined}>
            <input className="mono" value={url} placeholder="rtsp://user:password@192.168.1.64:554/…" spellCheck={false} autoComplete="off" onChange={(e) => setUrl(e.target.value)} />
          </Field>
        )}
        {urlProblem && <p className="field-error">{urlProblem}</p>}
        {camera.source === "prd1" && (
          <Field label="PRD 1 camera id"><input className="mono" value={externalId} maxLength={100} onChange={(e) => setExternalId(e.target.value)} /></Field>
        )}
        {streams && (
          <>
            <div className="field">
              <span>People this camera sees are mostly</span>
              <Segmented label="Default role" value={role} onChange={setRole} options={ROLES} />
              <span className="field-hint">People inside service, kitchen or bar zones always count as staff.</span>
            </div>
            <label className="field">
              <span className="range-label">Detections per second <b className="mono">{fps}</b></span>
              <input type="range" min={1} max={10} step={1} value={fps} onChange={(e) => setFps(Number(e.target.value))} />
              <span className="field-hint">More is smoother but uses more of the server’s processor.</span>
            </label>
            <label className="field">
              <span className="range-label">Detection confidence <b className="mono">{Math.round(conf * 100)}%</b></span>
              <input type="range" min={0.1} max={0.9} step={0.05} value={conf} onChange={(e) => setConf(Number(e.target.value))} />
              <span className="field-hint">Lower finds more people but may mistake objects for people.</span>
            </label>
            <Field label="Most people at once"><input type="number" min={1} max={500} value={maxPeople} onChange={(e) => setMaxPeople(Math.min(500, Math.max(1, Number(e.target.value) || 1)))} /></Field>
            {camera.source === "file" && (
              <label className="check-row"><input type="checkbox" checked={loop} onChange={(e) => setLoop(e.target.checked)} />Play the video on a loop</label>
            )}
            <label className="check-row">
              <input type="checkbox" checked={blur} disabled={privateHome} onChange={(e) => setBlur(e.target.checked)} />
              <span><ShieldCheck className="inline-icon" />Blur faces and heads in previews
                {privateHome && <span className="field-hint"> — always on in a private home</span>}</span>
            </label>
          </>
        )}
        <button type="submit" hidden aria-hidden="true" tabIndex={-1} />
      </form>
    </Modal>
  );
}
