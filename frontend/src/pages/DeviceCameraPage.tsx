import {
  ArrowLeft, Camera, CameraOff, LockKeyhole, Pause, Play, Power, RotateCw, ShieldCheck, SwitchCamera, TriangleAlert,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Link, useLocation, useParams, useSearchParams } from "react-router-dom";

import { camerasApi, pushSocketUrl, type CameraFull, type LanInfo, type PushResult } from "../api/cameras";
import { ApiError } from "../api/client";
import { Logo, Orbi } from "../components/brand";
import { celebrate } from "../components/celebrate";
import { CopyField, QrCode, useDocumentTitle } from "../components/ui";
import { DevicePusher, type PushState, type PushStats } from "../cameras/devicePush";
import { describeDevice } from "../cameras/model";
import { plural } from "../lib/format";
import { useAuth } from "../store/auth";
import "../cameras/device.css";

type Phase =
  | { kind: "intro" }
  | { kind: "starting" }
  | { kind: "live" }
  | { kind: "denied" }
  | { kind: "nocamera" }
  | { kind: "error"; message: string }
  | { kind: "closed"; message: string; code: number }
  | { kind: "ended" };

const BOX_COLORS = ["#FF9A4D", "#FF5E8A", "#FFC46B", "#FF6A4A"];
const boxColor = (id: string) => BOX_COLORS[[...id].reduce((h, c) => (h * 31 + c.charCodeAt(0)) >>> 0, 7) % BOX_COLORS.length];

/** What a non-browser camera is, for "“Door” is …". */
const SOURCE_PHRASE: Partial<Record<CameraFull["source"], string>> = {
  rtsp: "a CCTV / IP camera", file: "a looped video file", prd1: "fed by PRD 1",
};

const isPhone = () => /Android|iPhone|iPad|Mobile/i.test(navigator.userAgent)
  || (typeof window.matchMedia === "function" && window.matchMedia("(pointer: coarse) and (hover: none)").matches);

async function openCamera(facing: "environment" | "user", deviceId?: string): Promise<MediaStream> {
  const video: MediaTrackConstraints = deviceId
    ? { deviceId: { exact: deviceId }, width: { ideal: 1280 }, height: { ideal: 720 } }
    : { facingMode: { ideal: facing }, width: { ideal: 1280 }, height: { ideal: 720 } };
  return navigator.mediaDevices.getUserMedia({ video, audio: false });
}

/** A full-screen, always-dark message screen (no app shell). */
function Screen({ mood, title, children, actions }: {
  mood: "idle" | "thinking" | "happy" | "sad" | "wave" | "curious"; title: string; children?: ReactNode; actions?: ReactNode;
}) {
  return (
    <main className="device-screen dev-msg" data-theme="dark">
      <div className="dev-brand"><Logo compact size={26} /></div>
      <Orbi mood={mood} size={104} />
      <h1>{title}</h1>
      {children}
      {actions && <div className="dev-actions">{actions}</div>}
    </main>
  );
}

/**
 * Turns this phone or laptop into a live camera for the twin. Works with a pairing link (`?pair=`, no sign-in) or a
 * signed-in session. Streams JPEG frames over a WebSocket (~3 fps, waiting for each reply), draws the people the
 * server found and keeps the screen awake.
 */
export default function DeviceCameraPage() {
  const { cameraId = "" } = useParams();
  const [params] = useSearchParams();
  const location = useLocation();
  const pair = params.get("pair");
  const token = useAuth((s) => s.token);
  const auth = useMemo(() => ({ pair, token: pair ? null : token }), [pair, token]);
  useDocumentTitle("Device camera");

  const [phase, setPhase] = useState<Phase>({ kind: "intro" });
  const [conn, setConn] = useState<PushState>("connecting");
  const [result, setResult] = useState<PushResult | null>(null);
  const [stats, setStats] = useState<PushStats>({ fps: null, rttMs: null, frameSize: null });
  const [notice, setNotice] = useState<string | null>(null);
  const [paused, setPaused] = useState(false);
  const [facing, setFacing] = useState<"environment" | "user">("environment");
  const [devices, setDevices] = useState<MediaDeviceInfo[]>([]);
  const [deviceId, setDeviceId] = useState<string | undefined>(undefined);
  const [camera, setCamera] = useState<CameraFull | null>(null);
  const [missing, setMissing] = useState(false);
  const [lan, setLan] = useState<LanInfo | null>(null);
  const videoRef = useRef<HTMLVideoElement>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const pusher = useRef<DevicePusher | null>(null);
  const celebrated = useRef(false);
  const [viewport, setViewport] = useState(() => ({ w: window.innerWidth, h: window.innerHeight }));
  const secure = typeof window !== "undefined" && window.isSecureContext;
  useEffect(() => {
    const onResize = () => setViewport({ w: window.innerWidth, h: window.innerHeight });
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, []);
  const supported = typeof navigator !== "undefined" && !!navigator.mediaDevices?.getUserMedia;

  // Signed in: show the camera's name (and LAN hints when the page is not secure).
  useEffect(() => {
    if (!auth.token) return;
    camerasApi.get(cameraId).then(setCamera).catch((e) => {
      setCamera(null);
      setMissing(e instanceof ApiError && e.status === 404);
    });
    if (!secure) camerasApi.lan().then(setLan).catch(() => setLan(null));
  }, [auth.token, cameraId, secure]);

  const stopTracks = () => {
    streamRef.current?.getTracks().forEach((t) => t.stop());
    streamRef.current = null;
  };

  const attach = useCallback(async (stream: MediaStream) => {
    stopTracks();
    streamRef.current = stream;
    const v = videoRef.current;
    if (v) {
      v.srcObject = stream;
      await v.play().catch(() => { /* autoplay of a muted inline video is allowed; ignore races */ });
    }
    const settings = stream.getVideoTracks()[0]?.getSettings();
    if (settings?.facingMode === "user" || settings?.facingMode === "environment") setFacing(settings.facingMode);
    if (settings?.deviceId) setDeviceId(settings.deviceId);
    try {
      setDevices((await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === "videoinput"));
    } catch {
      setDevices([]);
    }
  }, []);

  const start = async () => {
    setPhase({ kind: "starting" });
    setNotice(null);
    try {
      const stream = await openCamera(facing, deviceId);
      setPhase({ kind: "live" });
      await attach(stream);
      const p = new DevicePusher(pushSocketUrl(cameraId, auth), videoRef.current!, {
        onState: (s, why) => {
          setConn(s);
          if (s === "open") setNotice(null);
          if (s === "closed" && why) {
            stopTracks();
            setPhase({ kind: "closed", message: why.message, code: why.code });
          }
        },
        onResult: (r, st) => {
          setResult(r);
          setStats(st);
          setNotice(r.warning ?? null);
          if (!celebrated.current && r.people > 0) {
            celebrated.current = true;
            celebrate({ x: window.innerWidth / 2, y: window.innerHeight * 0.75 });
          }
        },
        onError: (m) => setNotice(m),
      }, { hello: () => ({ device: describeDevice(navigator.userAgent), facing: streamRef.current?.getVideoTracks()[0]?.getSettings().facingMode ?? facing }) });
      pusher.current = p;
      p.start();
    } catch (e) {
      stopTracks();
      const name = (e as DOMException).name;
      if (name === "NotAllowedError" || name === "SecurityError") setPhase({ kind: "denied" });
      else if (name === "NotFoundError" || name === "OverconstrainedError" || name === "NotReadableError") setPhase({ kind: "nocamera" });
      else setPhase({ kind: "error", message: (e as Error).message || "The camera could not start." });
    }
  };

  const end = () => {
    pusher.current?.stop();
    pusher.current = null;
    stopTracks();
    setResult(null);
    setPaused(false);
    setPhase({ kind: "ended" });
  };

  // stop everything when leaving the page
  useEffect(() => () => {
    pusher.current?.stop();
    stopTracks();
  }, []);

  const togglePause = () => {
    const next = !paused;
    setPaused(next);
    pusher.current?.setPaused(next);
    if (next) setResult(null);
  };

  const switchCamera = async () => {
    try {
      let stream: MediaStream;
      if (!isPhone() && devices.length > 1) {
        // laptops: step through the cameras; phones: flip between the back and the front camera
        const i = devices.findIndex((d) => d.deviceId === deviceId);
        stream = await openCamera(facing, devices[(i + 1) % devices.length].deviceId);
      } else {
        stream = await openCamera(facing === "environment" ? "user" : "environment");
      }
      await attach(stream);
      if (videoRef.current) pusher.current?.setVideo(videoRef.current);
      setResult(null);
    } catch (e) {
      setNotice(`Could not switch camera: ${(e as Error).message}`);
    }
  };

  // Keep the screen awake while streaming (re-acquired when the page becomes visible again).
  const streaming = phase.kind === "live" && !paused;
  useEffect(() => {
    if (!streaming || !("wakeLock" in navigator)) return;
    let lock: WakeLockSentinel | null = null;
    let cancelled = false;
    const acquire = async () => {
      try {
        const l = await navigator.wakeLock.request("screen");
        if (cancelled) l.release().catch(() => {});
        else lock = l;
      } catch {
        /* not allowed (battery saver, iframe): the stream still works */
      }
    };
    acquire();
    const onVisible = () => {
      if (document.visibilityState === "visible") acquire();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      cancelled = true;
      document.removeEventListener("visibilitychange", onVisible);
      lock?.release().catch(() => {});
    };
  }, [streaming]);

  const here = isPhone() ? "phone" : "laptop";
  const signInState = { from: location.pathname + location.search };

  // ------------------------------------------------------------------------------------------- screens
  if (!secure) {
    const httpsUrl = `https://${window.location.host}${location.pathname}${location.search}`;
    return (
      <Screen mood="curious" title="This page needs a secure connection" actions={
        <a className="btn primary lg" href={httpsUrl}><LockKeyhole />Open the secure page</a>
      }>
        <p>Phones and browsers only share their camera with <b>https</b> pages. Open the secure address of this page — on another device, scan it:</p>
        <QrCode value={httpsUrl} size={168} label="QR code of the secure address of this page" />
        <div className="dev-copy"><CopyField value={httpsUrl} /></div>
        <p className="small">If it doesn’t open, Spatial Twin isn’t served over HTTPS on this network yet. Whoever runs it can start it in
          LAN mode (<span className="mono">npm run dev:lan</span>); accept the certificate warning once.</p>
        {lan?.hosts?.length ? <p className="small">This computer’s network address{lan.hosts.length > 1 ? "es" : ""}: <span className="mono">{lan.hosts.join(", ")}</span></p> : null}
      </Screen>
    );
  }
  if (!supported) {
    return (
      <Screen mood="sad" title="This browser can’t share its camera">
        <p>Open this page in a recent Chrome, Safari, Edge or Firefox.</p>
      </Screen>
    );
  }
  if (!auth.pair && !auth.token) {
    return (
      <Screen mood="curious" title="Scan the QR code to connect" actions={<Link className="btn primary lg" to="/login" state={signInState}>Sign in instead</Link>}>
        <p>Open this camera from the QR code on the Cameras page — it lets this {here} stream without signing in. Or sign in with an account that manages cameras.</p>
      </Screen>
    );
  }
  if (missing) {
    return (
      <Screen mood="sad" title="Camera not found" actions={<Link className="btn primary lg" to="/"><ArrowLeft />Back to Spatial Twin</Link>}>
        <p>This camera was removed, or it belongs to another organisation. Add a new one on the Cameras page of your space.</p>
      </Screen>
    );
  }
  if (camera && camera.source !== "browser") {
    return (
      <Screen mood="curious" title="This camera streams by itself" actions={
        <Link className="btn primary lg" to={`/spaces/${camera.space_id}/cameras`}><ArrowLeft />Open the Cameras page</Link>
      }>
        <p>“{camera.name}” is {SOURCE_PHRASE[camera.source] ?? "not a browser camera"}, so this {here} can’t stream for it. To use this {here}, add a
          “This device’s camera” or “A phone” camera on the Cameras page.</p>
      </Screen>
    );
  }
  if (phase.kind === "intro") {
    return (
      <Screen mood="wave" title={`Turn this ${here} into a live camera`} actions={<button type="button" className="btn primary lg" onClick={start}><Camera />Start camera</button>}>
        <p>Point it at the room. People it sees appear on the twin as anonymous dots.</p>
        <p className="dev-privacy small"><ShieldCheck />Faces are blurred in previews and pictures are never stored.</p>
        {camera && <span className="chip dev-cam-chip"><Camera />{camera.name}</span>}
      </Screen>
    );
  }
  if (phase.kind === "denied") {
    return (
      <Screen mood="sad" title="Camera access is blocked" actions={<button type="button" className="btn primary lg" onClick={start}><RotateCw />Try again</button>}>
        <p>Allow the camera for this site — tap the lock or camera icon next to the address — then try again.</p>
      </Screen>
    );
  }
  if (phase.kind === "nocamera") {
    return (
      <Screen mood="sad" title="No camera found" actions={<button type="button" className="btn primary lg" onClick={start}><RotateCw />Try again</button>}>
        <p>This {here} has no camera we can use, or another app is using it. Close other apps that use the camera and try again.</p>
      </Screen>
    );
  }
  if (phase.kind === "error") {
    return (
      <Screen mood="sad" title="The camera didn’t start" actions={<button type="button" className="btn primary lg" onClick={start}><RotateCw />Try again</button>}>
        <p className="mono small">{phase.message}</p>
      </Screen>
    );
  }
  if (phase.kind === "closed") {
    return (
      <Screen mood="curious" title="Not streaming" actions={phase.code === 4409 || phase.code === 4404 ? <button type="button" className="btn primary lg" onClick={start}><RotateCw />Try again</button> : undefined}>
        <p>{phase.message}</p>
      </Screen>
    );
  }
  if (phase.kind === "ended") {
    return (
      <Screen mood="happy" title="Thanks — the camera is off" actions={<>
        <button type="button" className="btn primary lg" onClick={start}><Camera />Start again</button>
        {auth.token && <Link className="btn lg" to="/"><ArrowLeft />Back to Spatial Twin</Link>}
      </>}>
        <p>Nothing is recorded on this {here}. You can close this page.</p>
      </Screen>
    );
  }

  // live (or starting)
  const fs = result?.frame_size ?? stats.frameSize;
  const people = result?.people ?? 0;
  const headline = phase.kind === "starting" ? "Starting the camera…"
    : paused ? "Paused"
      : conn === "connecting" ? "Connecting to the twin…"
        : conn === "reconnecting" ? "Reconnecting…"
          : !result ? "Connected — warming up"
            : result.calibrated ? `Live in the twin · ${plural(people, "person", "people")}`
              : `Live · ${plural(people, "person", "people")} seen`;
  const sub = paused ? "The twin can’t see through this camera until you resume."
    : result && !result.calibrated ? "Calibrate this camera on the Cameras page to place people on the plan."
      : "Keep this page open — the screen stays awake while it streams.";
  const dotState = paused ? "paused" : conn === "open" && result ? "live" : conn === "reconnecting" ? "error" : "connecting";
  return (
    <main className="device-live" data-theme="dark">
      <video ref={videoRef} className="dev-video" muted playsInline autoPlay aria-label="Camera view" />
      {fs && result && !paused && (() => {
        // the video covers the screen (object-fit: cover, like this SVG's "slice"): u = one screen pixel in frame pixels
        const u = 1 / Math.max(viewport.w / fs[0], viewport.h / fs[1]);
        return (
          <svg className="dev-boxes" viewBox={`0 0 ${fs[0]} ${fs[1]}`} preserveAspectRatio="xMidYMid slice" aria-hidden="true">
            {result.detections.map((d) => {
              const [x1, y1, x2, y2] = d.bbox;
              const c = boxColor(d.id);
              const label = d.floor ? `${d.id} · on the plan` : d.id;
              return (
                <g key={d.id}>
                  <rect x={x1} y={y1} width={Math.max(1, x2 - x1)} height={Math.max(1, y2 - y1)} rx={12 * u} fill={c} fillOpacity={0.1} stroke={c} strokeWidth={3 * u} />
                  <g transform={`translate(${x1} ${Math.max(0, y1 - 24 * u)})`}>
                    <rect width={(label.length * 7.4 + 16) * u} height={20 * u} rx={10 * u} fill={c} />
                    <text x={8 * u} y={14 * u} fontSize={12 * u} fontWeight={700} fill="#1F130E" fontFamily="var(--font-mono)">{label}</text>
                  </g>
                </g>
              );
            })}
          </svg>
        );
      })()}
      <header className="dev-top">
        <Logo compact size={26} />
        <span className="dev-camname">{camera?.name ?? "Paired camera"}</span>
        <span className={`dev-conn ${dotState}`}><span className="dev-dot" />{dotState === "live" ? "Live" : dotState === "paused" ? "Paused" : dotState === "error" ? "Offline" : "Connecting"}</span>
      </header>
      <section className="dev-sheet" aria-live="polite">
        <div className="dev-status">
          <span className={`dev-orb ${dotState}`} aria-hidden="true" />
          <div className="dev-status-text">
            <b>{headline}</b>
            <span>{sub}</span>
          </div>
        </div>
        {notice && <p className="dev-notice"><TriangleAlert />{notice}</p>}
        <div className="dev-controls">
          {(devices.length > 1 || isPhone()) && (
            <button type="button" className="dev-btn" onClick={switchCamera} disabled={phase.kind !== "live"}><SwitchCamera /><span>Switch</span></button>
          )}
          <button type="button" className="dev-btn" onClick={togglePause} disabled={phase.kind !== "live"}>
            {paused ? <Play /> : <Pause />}<span>{paused ? "Resume" : "Pause"}</span>
          </button>
          <button type="button" className="dev-btn end" onClick={end}><Power /><span>End</span></button>
        </div>
        <div className="dev-meta mono">
          {stats.fps !== null && !paused ? <span>{stats.fps.toFixed(1)} fps</span> : null}
          {stats.rttMs !== null && !paused ? <span>{Math.round(stats.rttMs)} ms</span> : null}
          {result?.detect_ms !== null && result?.detect_ms !== undefined && !paused ? <span>detect {result.detect_ms} ms</span> : null}
          {fs ? <span>{fs[0]}×{fs[1]}</span> : null}
          {paused && <span><CameraOff className="dev-meta-icon" />not sending</span>}
        </div>
      </section>
    </main>
  );
}
