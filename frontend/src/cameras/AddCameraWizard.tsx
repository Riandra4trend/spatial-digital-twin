import {
  ArrowLeft, ArrowRight, Antenna, Cctv, Check, Crosshair, Film, Laptop, ShieldCheck, Smartphone, type LucideIcon,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { camerasApi, uploadCameraVideo, type CameraCreate, type CameraFull, type CameraSource } from "../api/cameras";
import { Orbi } from "../components/brand";
import { ErrorBox, Field, Modal } from "../components/ui";
import { toast } from "../store/toast";
import { checkStreamUrl, thisDeviceWord, URL_PATTERNS } from "./model";
import { DeviceConnectPanel, TestPanel, VideoPicker } from "./panels";

export type CameraKind = "rtsp" | "file" | "this_device" | "phone" | "prd1";
type Step = "type" | "details" | "connect" | "calibrate";

export interface KindDef { id: CameraKind; title: string; text: string; best: string; icon: LucideIcon; tone: "holo" | "sunset" | "mint" | "rose" }

/** The ways to connect a camera (picker cards in the wizard and on the empty Cameras page). */
export const CAMERA_KINDS: KindDef[] = [
  { id: "rtsp", title: "CCTV / IP camera", text: "An RTSP or HTTP stream from a camera on your network.", best: "Best for fixed cameras", icon: Cctv, tone: "holo" },
  { id: "file", title: "Video file", text: "Loop a recording as a virtual CCTV camera.", best: "Great for trying it out", icon: Film, tone: "sunset" },
  { id: "this_device", title: "This device’s camera", text: "Use this computer’s webcam, right now.", best: "Quickest test", icon: Laptop, tone: "mint" },
  { id: "phone", title: "A phone", text: "Scan a QR code and prop the phone up in the room.", best: "No extra hardware", icon: Smartphone, tone: "rose" },
];

const PRD1: KindDef = { id: "prd1", title: "PRD 1 feed", text: "Detections pushed by PRD 1 for one of its camera ids.", best: "Advanced", icon: Antenna, tone: "holo" };

const SOURCE: Record<CameraKind, CameraSource> = { rtsp: "rtsp", file: "file", this_device: "browser", phone: "browser", prd1: "prd1" };
const STEPS: { id: Step; label: string }[] = [
  { id: "type", label: "Type" }, { id: "details", label: "Details" }, { id: "connect", label: "Connect" }, { id: "calibrate", label: "Calibrate" },
];
const NAME_HINT: Record<CameraKind, string> = {
  rtsp: "Front door", file: "Lobby recording", this_device: "My laptop", phone: "Phone by the counter", prd1: "Counter cam",
};

const prettyName = (file: string) => {
  const base = file.replace(/\.[^.]+$/, "").replace(/[-_]+/g, " ").trim();
  return base ? base.charAt(0).toUpperCase() + base.slice(1, 60) : "";
};

export function KindCard({ kind, onPick, compact }: { kind: KindDef; onPick: () => void; compact?: boolean }) {
  const phone = kind.id === "this_device" && thisDeviceWord() === "phone";
  const Icon = phone ? Smartphone : kind.icon;
  const text = phone ? "Use this phone’s camera, right now." : kind.text;
  return (
    <button type="button" className={`kind-card ${kind.tone}${compact ? " compact" : ""}`} onClick={onPick}>
      <span className="kind-icon" aria-hidden="true"><Icon /></span>
      <span className="kind-text">
        <b>{kind.title}</b>
        <span className="kind-desc">{text}</span>
        {!compact && <span className="kind-best">{kind.best}</span>}
      </span>
      <ArrowRight className="kind-go" aria-hidden="true" />
    </button>
  );
}

function Stepper({ step, skipConnect }: { step: Step; skipConnect: boolean }) {
  const steps = skipConnect ? STEPS.filter((s) => s.id !== "connect") : STEPS;
  const at = steps.findIndex((s) => s.id === step);
  return (
    <ol className="wiz-steps" aria-label="Steps">
      {steps.map((s, i) => (
        <li key={s.id} className={i < at ? "done" : i === at ? "current" : ""} aria-current={i === at ? "step" : undefined}>
          <span className="wiz-num">{i < at ? <Check /> : i + 1}</span>
          <span className="wiz-label">{s.label}</span>
        </li>
      ))}
    </ol>
  );
}

/**
 * Add a camera in four friendly steps: pick the kind → name it (URL, video or PRD 1 id) → connect (connection test
 * with a snapshot, or the device/QR pairing) → calibrate now or later.
 */
export function AddCameraWizard({ spaceId, initialKind, onClose, onCreated, onCalibrate }: {
  spaceId: string;
  initialKind?: CameraKind | null;
  onClose: () => void;
  onCreated: (camera: CameraFull) => void;
  onCalibrate: (camera: CameraFull) => void;
}) {
  const [step, setStep] = useState<Step>(initialKind ? "details" : "type");
  const [kind, setKind] = useState<CameraKind | null>(initialKind ?? null);
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const [urlTouched, setUrlTouched] = useState(false);
  const [file, setFile] = useState<File | null>(null);
  const [extId, setExtId] = useState("");
  const [size, setSize] = useState<[number, number]>([1920, 1080]);
  const [camera, setCamera] = useState<CameraFull | null>(null);
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState<number | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [uploaded, setUploaded] = useState(false);
  const abort = useRef<AbortController | null>(null);
  useEffect(() => () => abort.current?.abort(), []);

  const def = kind === "prd1" ? PRD1 : CAMERA_KINDS.find((k) => k.id === kind) ?? null;
  const urlProblem = kind === "rtsp" ? checkStreamUrl(url) : null;
  const sameUrl = !!camera && camera.source === "rtsp" && !url.trim();
  const canSubmit = !!name.trim() && !busy && (kind !== "rtsp" || !urlProblem || sameUrl) && (kind !== "file" || !!file || uploaded)
    && (kind !== "prd1" || !!extId.trim());

  const pick = (k: CameraKind) => {
    setKind(k);
    setStep("details");
    setError(null);
  };

  const submit = async () => {
    if (!kind || !canSubmit) return;
    setBusy(true);
    setError(null);
    try {
      let cam = camera;
      if (!cam) {
        const body: CameraCreate = { name: name.trim(), source: SOURCE[kind] };
        if (kind === "rtsp") body.rtsp_url = url.trim();
        if (kind === "prd1") {
          body.external_id = extId.trim();
          body.image_size = size;
        }
        cam = await camerasApi.create(spaceId, body);
        setCamera(cam);
        onCreated(cam);
      } else {
        const patch: Parameters<typeof camerasApi.update>[1] = {};
        if (name.trim() !== cam.name) patch.name = name.trim();
        if (kind === "rtsp" && url.trim()) patch.rtsp_url = url.trim();
        if (kind === "prd1" && extId.trim() !== (cam.external_id ?? "")) patch.external_id = extId.trim();
        if (Object.keys(patch).length) {
          cam = await camerasApi.update(cam.id, patch);
          setCamera(cam);
          onCreated(cam);
        }
      }
      if (kind === "file" && file && !uploaded) {
        abort.current = new AbortController();
        setProgress(0);
        cam = await uploadCameraVideo(cam.id, file, { signal: abort.current.signal, onProgress: (s, t) => setProgress(t ? Math.min(0.999, s / t) : null) });
        setProgress(1);
        setUploaded(true);
        setCamera(cam);
        onCreated(cam);
        toast.success("Video uploaded — it now plays as a camera");
      }
      setStep(kind === "prd1" ? "calibrate" : "connect");
    } catch (e) {
      if ((e as Error).name !== "AbortError") setError(e);
    } finally {
      setBusy(false);
      setProgress(null);
    }
  };

  const title = step === "type" ? "Add a camera" : def ? `Add a camera · ${def.title}` : "Add a camera";
  let body;
  let footer;
  if (step === "type") {
    body = (
      <div className="stack">
        <p className="muted wiz-lead">How will this camera see the room? You can mix them — a CCTV, a video and a phone all feed the same twin.</p>
        <div className="kind-grid">{CAMERA_KINDS.map((k) => <KindCard key={k.id} kind={k} onPick={() => pick(k.id)} />)}</div>
        <KindCard kind={PRD1} compact onPick={() => pick("prd1")} />
      </div>
    );
    footer = <button type="button" className="btn" onClick={onClose}>Cancel</button>;
  } else if (step === "details" && kind) {
    body = (
      <form className="stack wiz-form" onSubmit={(e) => { e.preventDefault(); submit(); }}>
        <Field label="Camera name" hint="Shown on tiles, the plan and alerts.">
          <input value={name} maxLength={200} placeholder={`e.g. ${NAME_HINT[kind]}`} onChange={(e) => setName(e.target.value)} autoFocus />
        </Field>
        {kind === "rtsp" && (
          <>
            <Field label="Stream address" hint={camera?.url_masked ? `Now: ${camera.url_masked} — leave empty to keep it.` : "The password stays on your server; we only ever show it masked."}>
              <input className="mono" value={url} inputMode="url" autoComplete="off" spellCheck={false}
                placeholder="rtsp://user:password@192.168.1.64:554/Streaming/Channels/101"
                onChange={(e) => setUrl(e.target.value)} onBlur={() => setUrlTouched(true)} aria-invalid={urlTouched && !!urlProblem && !sameUrl} />
            </Field>
            {urlTouched && urlProblem && !sameUrl && <p className="field-error">{urlProblem}</p>}
            <details className="url-help">
              <summary>Common address patterns</summary>
              <ul>
                {URL_PATTERNS.map((p) => (
                  <li key={p.brand}>
                    <button type="button" className="pattern" onClick={() => { setUrl(p.url); setUrlTouched(true); }}>
                      <b>{p.brand}</b>
                      <span className="mono">{p.url}</span>
                      {p.note && <span className="small muted">{p.note}</span>}
                    </button>
                  </li>
                ))}
              </ul>
              <p className="small muted">Replace the user, password and address with your camera’s. MJPEG, HLS (.m3u8) and plain MP4 links work too.</p>
            </details>
          </>
        )}
        {kind === "file" && (
          <VideoPicker file={file} progress={progress} disabled={busy || uploaded} onFile={(f) => {
            setFile(f);
            setUploaded(false);
            if (!name.trim()) setName(prettyName(f.name));
          }} />
        )}
        {(kind === "this_device" || kind === "phone") && (
          <div className="info-box small">
            {kind === "phone"
              ? "Next you’ll get a QR code. The phone streams from its browser — no app to install."
              : "Next, the camera page opens in a new tab. Keep it open while it streams."}
          </div>
        )}
        {kind === "prd1" && (
          <>
            <Field label="PRD 1 camera id" hint="The id PRD 1 uses in its detections, e.g. cam-counter.">
              <input className="mono" value={extId} maxLength={100} onChange={(e) => setExtId(e.target.value)} />
            </Field>
            <div className="row wrap">
              <Field label="Image width (px)"><input type="number" min={16} max={16384} value={size[0]} onChange={(e) => setSize([Number(e.target.value) || 0, size[1]])} /></Field>
              <Field label="Image height (px)"><input type="number" min={16} max={16384} value={size[1]} onChange={(e) => setSize([size[0], Number(e.target.value) || 0])} /></Field>
            </div>
          </>
        )}
        {kind !== "prd1" && (
          <p className="wiz-privacy small"><ShieldCheck />Faces and heads are blurred in every preview, and camera images are never stored.</p>
        )}
        <ErrorBox error={error} />
        <button type="submit" hidden aria-hidden="true" tabIndex={-1} />
      </form>
    );
    footer = <>
      {!camera && <button type="button" className="btn ghost" onClick={() => { setStep("type"); setError(null); }}><ArrowLeft />Back</button>}
      <span className="spacer" />
      <button type="button" className="btn" onClick={onClose}>Cancel</button>
      <button type="button" className="btn primary" disabled={!canSubmit} onClick={submit}>
        {busy ? <span className="spin" /> : null}
        {camera ? (kind === "file" && !uploaded ? "Upload video" : "Save and continue") : kind === "file" ? "Add and upload" : "Add camera"}
      </button>
    </>;
  } else if (step === "connect" && camera) {
    body = (kind === "this_device" || kind === "phone")
      ? <DeviceConnectPanel camera={camera} show={kind === "phone" ? "phone" : "both"} />
      : <TestPanel camera={camera} onEdit={() => { setStep("details"); setUrl(""); }} />;
    footer = <>
      <span className="spacer" />
      <button type="button" className="btn" onClick={onClose}>Close</button>
      <button type="button" className="btn primary" onClick={() => setStep("calibrate")}>Next<ArrowRight /></button>
    </>;
  } else if (camera) {
    body = (
      <div className="wiz-done">
        <Orbi mood="wave" size={104} />
        <h3>“{camera.name}” is set up!</h3>
        <p className="muted">One last step: show us where this camera looks. Click 4 spots on the floor in its picture and the
          same spots on the plan — it takes about a minute and puts people in the right place on the twin.</p>
      </div>
    );
    footer = <>
      <span className="spacer" />
      <button type="button" className="btn" onClick={onClose}>Later</button>
      <button type="button" className="btn primary" onClick={() => onCalibrate(camera)}><Crosshair />Calibrate now</button>
    </>;
  }

  return (
    <Modal title={title} size="lg" onClose={() => { abort.current?.abort(); onClose(); }} footer={<div className="wiz-foot">{footer}</div>}>
      <div className="wiz">
        <Stepper step={step} skipConnect={kind === "prd1"} />
        {body}
      </div>
    </Modal>
  );
}
