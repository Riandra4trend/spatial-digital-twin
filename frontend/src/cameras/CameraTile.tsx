import {
  Crosshair, Ellipsis, ExternalLink, Film, MonitorSmartphone, Play, PlugZap, Settings2, Square, Trash2, TriangleAlert,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { camerasApi, isStreamSource, type CameraFull } from "../api/cameras";
import { celebrate } from "../components/celebrate";
import { CAMERA_SOURCE_ICON, iconFor } from "../components/icons";
import { Chip, Popover } from "../components/ui";
import { toast } from "../store/toast";
import { CameraMedia } from "./CameraMedia";
import { cameraPhase, deviceLabel, deviceLink, isCalibrated, streamNumbers } from "./model";
import { PeopleChip } from "./panels";

export type TileAction = "calibrate" | "settings" | "test" | "video" | "device" | "remove";

const cx = (...parts: (string | false | null | undefined)[]) => parts.filter(Boolean).join(" ");

function subtitle(cam: CameraFull): string {
  switch (cam.source) {
    case "rtsp": return cam.url_masked || "CCTV / IP camera";
    case "file": return cam.stream?.has_file ? "Video file · plays on a loop" : "Video file · no video yet";
    case "browser": return cam.stream?.device ? `Browser · ${deviceLabel(cam.stream.device)}` : "Phone or laptop browser";
    default: return cam.external_id ? `PRD 1 · ${cam.external_id}` : "PRD 1 feed";
  }
}

/**
 * One camera as a 16:9 media card: live preview (or still, or art) with status / people HUD, the name, source and
 * stream numbers, and Start/Stop, Calibrate and a ⋯ menu. A live tile glows teal.
 */
export function CameraTile({ camera, canManage, onAction, onChanged, highlight }: {
  camera: CameraFull;
  canManage: boolean;
  onAction: (action: TileAction, camera: CameraFull) => void;
  onChanged: (camera: CameraFull) => void;
  highlight?: boolean;
}) {
  const phase = cameraPhase(camera);
  const calibrated = isCalibrated(camera);
  const live = phase.phase === "live";
  const Icon = iconFor(CAMERA_SOURCE_ICON, camera.source);
  const stream = isStreamSource(camera.source) ? camera.stream : null;
  const [busy, setBusy] = useState(false);
  const started = useRef(false);
  const ref = useRef<HTMLElement>(null);

  // Celebrate when a camera the user just started actually goes live.
  useEffect(() => {
    if (live && started.current) {
      started.current = false;
      const r = ref.current?.getBoundingClientRect();
      celebrate(r ? { x: r.left + r.width / 2, y: r.top + r.height / 3 } : undefined);
      toast.success(`${camera.name} is live`);
    }
  }, [live, camera.name]);

  const toggle = async () => {
    if (!stream) return;
    setBusy(true);
    try {
      const updated = stream.enabled ? await camerasApi.stop(camera.id) : await camerasApi.start(camera.id);
      started.current = !stream.enabled;
      onChanged(updated);
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(false);
    }
  };

  const numbers = live ? streamNumbers(camera.stream) : "";
  // a browser camera without its device: connecting one is the next step (Stop moves into the menu)
  const waiting = phase.phase === "waiting_device";
  const raw = camera.status === "calibration_failed" ? camera.calibration?.auto_error || "automatic calibration failed"
    : phase.detail ?? (phase.phase === "live" ? stream?.last_error : null);
  const note = raw ? raw.charAt(0).toUpperCase() + raw.slice(1) : null;
  const rms = camera.calibration?.rms_error_m;

  return (
    <article ref={ref} id={`cam-${camera.id}`} className={cx("cam-tile", live && "is-live", highlight && "flash")} aria-label={camera.name}>
      <div className="cam-media">
        <CameraMedia camera={camera} canManage={canManage} artLabel={phase.hint} />
        <div className="hud-tl">
          <span className={`badge ${phase.tone}`} title={phase.hint}>{phase.label}</span>
          {camera.status === "calibrating" ? <span className="badge info pulse">Calibrating…</span>
            : !calibrated && <span className="badge warn" title="Calibrate to place people on the plan">Needs calibration</span>}
        </div>
        {live && <div className="hud-tr"><PeopleChip n={camera.stream?.people ?? 0} /></div>}
        <div className="cam-caption">
          <span className="cam-source" title={camera.source}><Icon /></span>
          <span className="cam-title">
            <b className="truncate" title={camera.name}>{camera.name}</b>
            <span className="cam-sub truncate">{subtitle(camera)}</span>
          </span>
          {numbers && <span className="cam-numbers mono">{numbers}</span>}
        </div>
      </div>
      {note && <p className="cam-note"><TriangleAlert />{note}</p>}
      <footer className="cam-foot">
        {canManage && waiting && (
          <button type="button" className="btn sm holo" onClick={() => onAction("device", camera)}><MonitorSmartphone />Connect</button>
        )}
        {canManage && phase.phase === "needs_video" && (
          <button type="button" className="btn sm holo" onClick={() => onAction("video", camera)}><Film />Upload video</button>
        )}
        {canManage && stream && !waiting && phase.phase !== "needs_video" && (
          <button type="button" className={cx("btn sm", stream.enabled ? "" : "primary")} disabled={busy} onClick={toggle}
            aria-label={stream.enabled ? `Stop ${camera.name}` : `Start ${camera.name}`}>
            {busy ? <span className="spin" /> : stream.enabled ? <Square /> : <Play />}{stream.enabled ? "Stop" : "Start"}
          </button>
        )}
        {canManage && (
          <button type="button" className={cx("btn sm", !calibrated && "active")} onClick={() => onAction("calibrate", camera)}>
            <Crosshair />{calibrated ? "Recalibrate" : "Calibrate"}
          </button>
        )}
        <span className="spacer" />
        {calibrated && rms !== undefined && rms !== null && (
          <Chip tone={camera.status === "calibration_poor" ? "warn" : "default"} title="Calibration error (RMS)" className="cam-rms">
            ±{Math.max(1, Math.round(rms * 100))} cm
          </Chip>
        )}
        {canManage && (
          <Popover align="end" role="menu" label={`${camera.name} actions`}
            trigger={<button type="button" className="btn ghost icon sm" aria-label={`More actions for ${camera.name}`} title="More"><Ellipsis /></button>}>
            {(close) => (
              <div className="menu">
                <button type="button" className="menu-item" onClick={() => { close(); onAction("settings", camera); }}><Settings2 />Settings</button>
                {waiting && <button type="button" className="menu-item" onClick={() => { close(); toggle(); }}><Square />Stop this camera</button>}
                {(camera.source === "rtsp" || (camera.source === "file" && camera.stream?.has_file)) && (
                  <button type="button" className="menu-item" onClick={() => { close(); onAction("test", camera); }}><PlugZap />Test connection</button>
                )}
                {camera.source === "file" && (
                  <button type="button" className="menu-item" onClick={() => { close(); onAction("video", camera); }}><Film />{camera.stream?.has_file ? "Replace the video" : "Upload a video"}</button>
                )}
                {camera.source === "browser" && <>
                  <button type="button" className="menu-item" onClick={() => { close(); onAction("device", camera); }}><MonitorSmartphone />Connect a device</button>
                  <a className="menu-item" href={deviceLink(window.location.origin, camera.id)} target="_blank" rel="noopener" onClick={close}><ExternalLink />Open camera page here</a>
                </>}
                <div className="menu-sep" />
                <button type="button" className="menu-item danger" onClick={() => { close(); onAction("remove", camera); }}><Trash2 />Remove camera</button>
              </div>
            )}
          </Popover>
        )}
      </footer>
    </article>
  );
}
