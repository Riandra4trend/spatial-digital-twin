import { useEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";

import type { CameraFull } from "../api/cameras";
import { CAMERA_SOURCE_ICON, iconFor } from "../components/icons";
import { useDocumentVisible } from "../live/data";
import { seedArt } from "../theme/art";
import { useMjpegSlot, useOnScreen, useSnapshot, useStill, useStreamInfo } from "./media";
import "./cameras.css";

/** Illustrated stand-in when there is no picture: seeded warm/holo glow, a floor grid and the source icon. */
export function CameraArt({ camera, label, children }: {
  camera: Pick<CameraFull, "id" | "source">; label?: ReactNode; children?: ReactNode;
}) {
  const Icon = iconFor(CAMERA_SOURCE_ICON, camera.source);
  const art = seedArt(camera.id);
  return (
    <div className="cam-art" style={{ "--art-from": art.from, "--art-to": art.to } as CSSProperties}>
      <span className="cam-art-floor" aria-hidden="true" />
      <span className="cam-art-icon" aria-hidden="true"><Icon /></span>
      {label && <span className="cam-art-label">{label}</span>}
      {children}
    </div>
  );
}

/**
 * The picture of a camera: a live MJPEG preview while it streams (a few at a time, only on screen and in a visible
 * tab), else refreshed snapshots, else its calibration still, else illustrated art. Previews are blurred server-side
 * and never stored. People without camera:manage only see the art.
 */
export function CameraMedia({ camera, canManage, mode = "mjpeg", artLabel, fit = "cover" }: {
  camera: CameraFull;
  canManage: boolean;
  /** "snapshot" refreshes a still every 1.5 s instead of holding an MJPEG connection (small thumbnails). */
  mode?: "mjpeg" | "snapshot";
  artLabel?: ReactNode;
  fit?: "cover" | "contain";
}) {
  const ref = useRef<HTMLDivElement>(null);
  const onScreen = useOnScreen(ref);
  const visible = useDocumentVisible();
  const streaming = camera.stream?.state === "running";
  const info = useStreamInfo(camera, canManage);
  const slot = useMjpegSlot(mode === "mjpeg" && streaming && onScreen && visible && !!info);
  const [broken, setBroken] = useState(false);
  const [gen, setGen] = useState(0);
  const [loaded, setLoaded] = useState(false);

  // The server ends an MJPEG response after 10 minutes: reconnect a little before that.
  useEffect(() => {
    if (!slot) return;
    const t = setInterval(() => setGen((g) => g + 1), 9 * 60_000);
    return () => clearInterval(t);
  }, [slot]);
  // After an MJPEG error, use snapshots for a while, then try streaming again.
  useEffect(() => {
    if (!broken) return;
    const t = setTimeout(() => setBroken(false), 15_000);
    return () => clearTimeout(t);
  }, [broken]);

  const mjpeg = slot && !broken && info ? `${info.preview_url}&g=${gen}` : null;
  useEffect(() => setLoaded(false), [mjpeg]);
  // Only ask for pictures that can exist (404s are noise): a live frame once the stream has delivered one, else the
  // calibration still (stored when the camera was calibrated).
  const hasFrame = streaming && !!camera.stream?.last_frame_at;
  const hasStill = !!camera.calibration?.homography;
  // with MJPEG: one snapshot to show until the first streamed frame arrives; otherwise refreshed snapshots
  const snapshot = useSnapshot(info?.snapshot_url ?? null, hasFrame && !mjpeg ? 1500 : null, (!mjpeg || !loaded) && onScreen && visible && (hasFrame || hasStill));
  const still = useStill(camera.id, canManage && camera.source === "prd1" && hasStill && onScreen);
  const alt = `${camera.name}: ${streaming ? "live preview" : "camera picture"} (people are blurred)`;

  let content: ReactNode;
  if (mjpeg) {
    content = (
      <>
        {snapshot.src && !loaded && <img className="cam-img" src={snapshot.src} alt="" aria-hidden="true" style={{ objectFit: fit }} />}
        <img className="cam-img" src={mjpeg} alt={alt} style={{ objectFit: fit }} onLoad={() => setLoaded(true)} onError={() => setBroken(true)} />
      </>
    );
  } else if (snapshot.src) {
    content = <img className="cam-img" src={snapshot.src} alt={alt} style={{ objectFit: fit }} />;
  } else if (still) {
    content = <img className="cam-img" src={still.url} alt={alt} style={{ objectFit: fit }} />;
  } else {
    content = <CameraArt camera={camera} label={artLabel} />;
  }
  return (
    <div ref={ref} className="cam-media-fill">
      {content}
      {streaming && canManage && !mjpeg && !snapshot.src && <span className="cam-media-wait skeleton" aria-hidden="true" />}
    </div>
  );
}
