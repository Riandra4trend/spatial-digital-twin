import { LockKeyhole } from "lucide-react";
import { useEffect, useState, type ReactNode, type RefObject } from "react";
import { Link } from "react-router-dom";

import { api } from "../api/client";
import { prefersReducedMotion } from "../components/celebrate";

/** Brings the camera stage (viewfinder and controls) fully into view once `active` turns true. */
export function useRevealOnStart(ref: RefObject<HTMLElement | null>, active: boolean) {
  useEffect(() => {
    if (!active) return;
    const t = window.setTimeout(() => ref.current?.scrollIntoView({ behavior: prefersReducedMotion() ? "auto" : "smooth", block: "end" }), 80);
    return () => window.clearTimeout(t);
  }, [ref, active]);
}

/** Live camera preview (muted, inline) sized to the stream's aspect ratio, with overlay children. */
export function Viewfinder({ stream, videoRef, children, className }: {
  stream: MediaStream | null; videoRef: RefObject<HTMLVideoElement | null>; children?: ReactNode; className?: string;
}) {
  const [ratio, setRatio] = useState<number | null>(null);
  const [mirrored, setMirrored] = useState(false);
  useEffect(() => {
    const v = videoRef.current;
    if (!v) return;
    v.srcObject = stream;
    if (stream) v.play().catch(() => undefined);
    const facing = stream?.getVideoTracks()[0]?.getSettings().facingMode;
    setMirrored(facing === "user");
  }, [stream, videoRef]);
  return (
    <div className={`viewfinder${className ? ` ${className}` : ""}`} style={{ ["--vf-ratio" as string]: ratio ?? 16 / 9 }}>
      <video ref={videoRef} muted playsInline autoPlay className={mirrored ? "mirrored" : undefined}
        onLoadedMetadata={(e) => {
          const v = e.currentTarget;
          if (v.videoWidth && v.videoHeight) setRatio(v.videoWidth / v.videoHeight);
        }} />
      {children}
    </div>
  );
}

/** Explains why the camera is unavailable on plain-http pages, with the LAN https address when the API knows it. */
export function InsecureNotice({ spaceId, what }: { spaceId: string; what: string }) {
  const [hint, setHint] = useState<string | null>(null);
  useEffect(() => {
    let alive = true;
    api.get<{ https_hint?: string }>("/system/lan").then((r) => alive && setHint(r.https_hint || null)).catch(() => undefined);
    return () => {
      alive = false;
    };
  }, []);
  return (
    <div className="cap-notice">
      <span className="cap-notice-icon" aria-hidden="true"><LockKeyhole /></span>
      <div className="stack" style={{ gap: 8 }}>
        <h3>{what} needs a secure page</h3>
        <p className="muted">
          Browsers only share the camera with pages opened over <b>https</b> (or on this computer at localhost). Open this page through
          an https address, or use one of these, which work anywhere:
        </p>
        {hint && <p className="small muted">{hint}</p>}
        <div className="cluster">
          <Link className="btn sm" to={`/spaces/${spaceId}/capture?method=shoot`}>Take photos with your camera app</Link>
          <Link className="btn sm" to={`/spaces/${spaceId}/capture?method=video`}>Upload a video</Link>
        </div>
      </div>
    </div>
  );
}
