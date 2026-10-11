import {
  CircleCheck, ExternalLink, Film, Gauge, Laptop, Pencil, Ratio, RotateCw, Smartphone, Timer, TriangleAlert, Users,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import { camerasApi, type CameraFull, type CameraTestResult, type LanInfo, type Pairing } from "../api/cameras";
import { Orbi } from "../components/brand";
import { celebrate } from "../components/celebrate";
import { Chip, CopyField, Dropzone, errorText, Progress, QrCode, Skeleton } from "../components/ui";
import { fmtBytes, fmtTime, plural } from "../lib/format";
import { toast } from "../store/toast";
import { useCameraWatch } from "./hooks";
import { deviceLabel, deviceLink, isLocalHostname } from "./model";

const TIPS: Record<string, string[]> = {
  rtsp: [
    "Check the user name and password in the address.",
    "Is the camera on the same network as this server? Try its address on this computer first.",
    "RTSP usually uses port 554; HTTP cameras use 80 or 8080.",
    "Try the lighter sub stream (…/102, subtype=1 or _sub).",
    "Some cameras need RTSP switched on in their own settings.",
  ],
  file: [
    "Use an MP4 (H.264), WebM, MOV, AVI or MKV video.",
    "If it keeps failing, export the video again with a common codec.",
  ],
};

/** Server messages are lower-case fragments ("could not connect: …"): show them as a sentence. */
const sentence = (s: string) => (s ? s.charAt(0).toUpperCase() + s.slice(1) : s);

/** Opens the camera once on the server and shows the first (blurred) picture, or a friendly error with tips. */
export function TestPanel({ camera, auto = true, onEdit }: { camera: CameraFull; auto?: boolean; onEdit?: () => void }) {
  const [state, setState] = useState<{ status: "idle" | "testing" | "ok" | "failed"; result?: CameraTestResult; error?: unknown }>({ status: "idle" });
  const run = useCallback(async () => {
    setState({ status: "testing" });
    try {
      const result = await camerasApi.test(camera.id);
      setState({ status: result.ok ? "ok" : "failed", result });
    } catch (error) {
      setState({ status: "failed", error });
    }
  }, [camera.id]);
  useEffect(() => {
    if (auto) run();
  }, [auto, run]);

  const r = state.result;
  if (state.status === "idle") {
    return (
      <div className="test-panel center">
        <Orbi mood="idle" size={80} />
        <button type="button" className="btn holo" onClick={run}><RotateCw />Test the connection</button>
      </div>
    );
  }
  if (state.status === "testing") {
    return (
      <div className="test-panel center" role="status" aria-live="polite">
        <Orbi mood="thinking" size={88} />
        <b>Connecting to {camera.name}…</b>
        <span className="small muted">Grabbing one picture — this takes up to 6 seconds.</span>
      </div>
    );
  }
  if (state.status === "ok" && r) {
    return (
      <div className="test-panel ok">
        <div className="test-shot">
          {r.snapshot ? <img src={r.snapshot} alt={`First picture from ${camera.name} (people blurred)`} /> : <div className="test-shot-empty"><Film /></div>}
          <span className="test-orbi"><Orbi mood="happy" size={58} /></span>
        </div>
        <div className="test-facts">
          <h3>It works!</h3>
          <p className="muted">We grabbed a picture and blurred anyone in it. The stream now starts on its own.</p>
          <div className="cluster">
            <Chip tone="ok" icon={<CircleCheck />}>Connected</Chip>
            {r.width && r.height ? <Chip icon={<Ratio />}>{r.width}×{r.height}</Chip> : null}
            {r.fps ? <Chip icon={<Gauge />}>{Math.round(r.fps)} fps</Chip> : null}
            <Chip icon={<Timer />}>{r.ms} ms</Chip>
          </div>
        </div>
      </div>
    );
  }
  const tips = TIPS[camera.source] ?? [];
  return (
    <div className="test-panel failed" role="alert">
      <Orbi mood="sad" size={80} />
      <div className="test-facts">
        <h3>We couldn’t reach the camera</h3>
        <p className="test-error">{sentence(r?.error || errorText(state.error))}</p>
        {tips.length > 0 && <ul className="tips">{tips.map((t) => <li key={t}>{t}</li>)}</ul>}
        <div className="cluster">
          <button type="button" className="btn" onClick={run}><RotateCw />Try again</button>
          {onEdit && <button type="button" className="btn ghost" onClick={onEdit}><Pencil />Edit details</button>}
        </div>
      </div>
    </div>
  );
}

/** Live/connected indicator for a browser camera; celebrates the moment its device starts streaming. */
export function DeviceStatus({ camera }: { camera: CameraFull }) {
  const { camera: cam, live } = useCameraWatch(camera.id, true);
  const was = useRef(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (live && !was.current) {
      const r = ref.current?.getBoundingClientRect();
      celebrate(r ? { x: r.left + r.width / 2, y: r.top } : undefined);
      toast.success(`${camera.name} is live`);
    }
    was.current = live;
  }, [live, camera.name]);
  const st = cam?.stream;
  return (
    <div ref={ref} className={`device-status ${live ? "live" : "waiting"}`} role="status" aria-live="polite">
      {live ? <CircleCheck /> : <span className="searching" aria-hidden="true" />}
      <span>
        {live ? <>Live! {st?.device ? <b>{deviceLabel(st.device)}</b> : "The device"} is streaming · {plural(st?.people ?? 0, "person", "people")} in view</>
          : st?.state === "stopped" ? "This camera is stopped — start it on the Cameras page."
            : "Waiting for a device to connect…"}
      </span>
    </div>
  );
}

/** QR code and link that open the device page on a phone (a 12-hour pairing token, no sign-in needed). */
export function PhonePairing({ camera }: { camera: CameraFull }) {
  const [pair, setPair] = useState<Pairing | null>(null);
  const [error, setError] = useState<unknown>(null);
  // undefined while the LAN addresses load (on localhost), null when unknown
  const [lan, setLan] = useState<LanInfo | null | undefined>(undefined);
  const local = isLocalHostname(window.location.hostname);
  useEffect(() => {
    let alive = true;
    camerasApi.pairing(camera.id).then((p) => alive && setPair(p)).catch((e) => alive && setError(e));
    return () => {
      alive = false;
    };
  }, [camera.id]);
  useEffect(() => {
    if (!local) return;
    let alive = true;
    camerasApi.lan().then((l) => alive && setLan(l)).catch(() => alive && setLan(null));
    return () => {
      alive = false;
    };
  }, [local]);
  const port = window.location.port ? `:${window.location.port}` : "";
  const lanOrigins = (lan?.hosts ?? []).map((h) => `${window.location.protocol}//${h}${port}`);
  const origin = local && lanOrigins.length ? lanOrigins[0] : window.location.origin;
  // on localhost, wait for the LAN address so the QR code never shows a link the phone cannot open
  const link = pair && (!local || lan !== undefined) ? deviceLink(origin, camera.id, pair.token) : null;
  const insecure = window.location.protocol === "http:";
  return (
    <div className="phone-pair">
      <div className="phone-qr">
        {link ? <QrCode value={link} size={168} label="QR code that opens the camera page on a phone" /> : error ? <Smartphone /> : <Skeleton width={168} height={168} radius={16} />}
      </div>
      <div className="phone-steps">
        <b className="phone-title"><Smartphone />A phone</b>
        {error ? <p className="test-error">{errorText(error)}</p> : (
          <ol className="steps">
            <li>Scan the code with the phone’s camera.</li>
            <li>Allow camera access and prop the phone up where it sees the floor.</li>
            <li>Keep the page open — it stays awake while it streams.</li>
          </ol>
        )}
        {link && <CopyField value={link} label="Or open this link on the phone" />}
        {local && lan !== undefined && (
          <div className="warn-box small">
            {lanOrigins.length
              ? <>Phones can’t open “localhost”, so the code uses this computer’s network address <b className="mono">{lanOrigins[0]}</b>. The phone must be on the same Wi-Fi.</>
              : <>Phones can’t open “localhost”. Open Spatial Twin with this computer’s network address (like http://192.168.1.20{port}) and make the code there.</>}
          </div>
        )}
        <details className="small trouble">
          <summary>Trouble connecting?</summary>
          <ul className="tips">
            <li>The phone and this computer must be on the same network.</li>
            {insecure && <li>Phones only share their camera with secure (https) pages. Serve Spatial Twin over HTTPS on your network (developers: <span className="mono">npm run dev:lan</span>) and accept the certificate once.</li>}
            {!insecure && lan?.https_hint && <li>{lan.https_hint}</li>}
          </ul>
        </details>
        {pair && <span className="small muted">The code works until {fmtTime(pair.expires_at)}.</span>}
      </div>
    </div>
  );
}

/** Both ways to connect a browser camera: this computer's webcam (new tab) or a phone (QR code). */
export function DeviceConnectPanel({ camera, show = "both" }: { camera: CameraFull; show?: "this_device" | "phone" | "both" }) {
  return (
    <div className="device-connect">
      {show !== "phone" && (
        <div className="device-opt">
          <span className="device-opt-icon"><Laptop /></span>
          <div className="device-opt-text">
            <b>This computer</b>
            <p className="small muted">Opens the camera page in a new tab. Allow camera access when the browser asks.</p>
            <button type="button" className="btn holo" onClick={() => window.open(deviceLink(window.location.origin, camera.id), "_blank", "noopener")}>
              <ExternalLink />Open the camera page
            </button>
          </div>
        </div>
      )}
      {show !== "this_device" && <PhonePairing camera={camera} />}
      <DeviceStatus camera={camera} />
    </div>
  );
}

export const VIDEO_ACCEPT = ".mp4,.mov,.webm,.avi,.mkv,video/mp4,video/quicktime,video/webm,video/x-msvideo,video/x-matroska";

/** Pick a video for a video-file camera (upload progress is shown by the caller). */
export function VideoPicker({ file, onFile, progress, disabled }: {
  file: File | null; onFile: (f: File) => void; progress?: number | null; disabled?: boolean;
}) {
  return (
    <div className="video-pick">
      <Dropzone accept={VIDEO_ACCEPT} onFiles={(f) => f[0] && onFile(f[0])} disabled={disabled}>
        <span className="dropzone-icon"><Film /></span>
        <b>{file ? file.name : "Drop a video here"}</b>
        <span className="small">{file ? `${fmtBytes(file.size)} · click to choose another` : "or click to choose · MP4, MOV, WebM, AVI or MKV, up to 1 GB"}</span>
      </Dropzone>
      {progress !== null && progress !== undefined && (
        <Progress value={progress} shimmer label={progress < 1 ? `Uploading · ${Math.round(progress * 100)}%` : "Checking the video…"} />
      )}
      {file && file.size > 1024 ** 3 && <div className="warn-box small"><TriangleAlert className="inline-icon" />This file is larger than 1 GB; please trim it first.</div>}
    </div>
  );
}

/** "3 people" chip for live tiles. */
export function PeopleChip({ n }: { n: number }) {
  return n > 0 ? <Chip tone="sunset" icon={<Users />}>{plural(n, "person", "people")}</Chip> : <Chip icon={<Users />}>Nobody in view</Chip>;
}
