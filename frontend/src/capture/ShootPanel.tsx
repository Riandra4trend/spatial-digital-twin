import { Aperture, Camera, Check, SwitchCamera } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import { IconButton } from "../components/ui";
import { plural } from "../lib/format";
import { toast } from "../store/toast";
import { cameraCount, cameraErrorText, deviceSupport, grabFrame, openCamera, stopStream, type Facing } from "./camera";
import { sortingMessage } from "./photos";
import { PhotoTips } from "./PhotosPanel";
import { PhotoUploadForm } from "./PhotoUploadForm";
import { usePhotoSet } from "./PhotoTray";
import { uploadLocked, useUploadFlow } from "./useUploadFlow";
import { useRevealOnStart, Viewfinder } from "./Viewfinder";

/**
 * "Take photos with this device": the phone's own camera app through a file input (works without https), or an
 * in-page shutter on a live preview where the browser allows the camera. Photos collect in a set, then upload.
 */
export function ShootPanel({ spaceId }: { spaceId: string }) {
  const support = useState(deviceSupport)[0];
  const set = usePhotoSet();
  const flow = useUploadFlow();
  const locked = uploadLocked(flow);
  const [stream, setStream] = useState<MediaStream | null>(null);
  const [facing, setFacing] = useState<Facing>("environment");
  const [cameras, setCameras] = useState(0);
  const [starting, setStarting] = useState(false);
  const [usedInPage, setUsedInPage] = useState(false);
  const [flash, setFlash] = useState(0);
  const [note, setNote] = useState<string | null>(null);
  const video = useRef<HTMLVideoElement>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const shots = useRef(0);
  const stageRef = useRef<HTMLDivElement>(null);
  useRevealOnStart(stageRef, !!stream);

  const close = useCallback(() => {
    stopStream(streamRef.current);
    streamRef.current = null;
    setStream(null);
  }, []);
  useEffect(() => () => stopStream(streamRef.current), []);
  useEffect(() => {
    if (locked) close();
  }, [locked, close]);

  const open = async (which: Facing = facing) => {
    setStarting(true);
    try {
      stopStream(streamRef.current);
      const s = await openCamera(which);
      streamRef.current = s;
      setStream(s);
      setFacing(which);
      setUsedInPage(true);
      cameraCount().then(setCameras);
    } catch (e) {
      const { title, text } = cameraErrorText(e);
      toast.error(`${title}. ${text}`);
    } finally {
      setStarting(false);
    }
  };

  const shoot = async () => {
    const v = video.current;
    if (!v) return;
    const file = await grabFrame(v, ++shots.current);
    if (!file) return;
    set.add([file]);
    setFlash((n) => n + 1);
  };

  const fromCameraApp = (files: FileList | null) => {
    if (!files?.length) return;
    setNote(sortingMessage(set.add(Array.from(files))));
  };

  const count = set.photos.length;
  const last = set.photos[count - 1];
  return (
    <div className="stack">
      {stream ? (
        <div className="record-stage" ref={stageRef}>
          <Viewfinder stream={stream} videoRef={video}>
            {flash > 0 && <span key={flash} className="vf-flash" aria-hidden="true" />}
            <div className="vf-top">
              <span className="vf-pill"><span className="mono">{count}</span>{count === 1 ? "photo" : "photos"} · take one every step or two</span>
              {cameras > 1 && <IconButton icon={<SwitchCamera />} label="Switch camera" className="vf-icon" onClick={() => void open(facing === "environment" ? "user" : "environment")} />}
            </div>
            <div className="vf-controls">
              {last ? <img className="vf-last" src={last.url} alt={`Last photo (${count})`} /> : <span className="vf-last empty" />}
              <button type="button" className="vf-shutter" onClick={() => void shoot()} aria-label="Take photo"><span className="vf-shutter-core" /></button>
              <button type="button" className="btn sm vf-done" onClick={close}><Check />Done</button>
            </div>
          </Viewfinder>
          <p className="small muted record-note">{count < 20 ? `${plural(count, "photo")} so far — aim for 20 or more, overlapping each other.` : "Great coverage! Tap Done to review and upload."}</p>
        </div>
      ) : count > 0 ? (
        <div className="shoot-more">
          <label className={`btn${locked ? " disabled" : ""}`}>
            <input type="file" accept="image/*" capture="environment" multiple className="visually-hidden" disabled={locked} onChange={(e) => {
              fromCameraApp(e.target.files);
              e.target.value = "";
            }} />
            <Camera />Take more with the camera app
          </label>
          {support.camera && (
            <button type="button" className="btn" onClick={() => void open()} disabled={starting || locked}>
              {starting ? <span className="spin" /> : <Aperture />}Back to the in-page camera
            </button>
          )}
        </div>
      ) : (
        <div className="cap-drop-layout">
          <div className="shoot-options">
            <label className={`shoot-option${locked ? " disabled" : ""}`}>
              <input type="file" accept="image/*" capture="environment" multiple className="visually-hidden" disabled={locked} onChange={(e) => {
                fromCameraApp(e.target.files);
                e.target.value = "";
              }} />
              <span className="shoot-option-icon" aria-hidden="true"><Camera /></span>
              <span className="shoot-option-text">
                <b>Use your camera app</b>
                <span className="small muted">Opens the phone's camera (a file picker on computers). Works on any connection. Repeat for each photo.</span>
              </span>
            </label>
            {support.camera ? (
              <button type="button" className="shoot-option" onClick={() => void open()} disabled={starting || locked}>
                <span className="shoot-option-icon holo" aria-hidden="true">{starting ? <span className="spin" /> : <Aperture />}</span>
                <span className="shoot-option-text">
                  <b>In-page camera</b>
                  <span className="small muted">A live viewfinder with a shutter button: snap many photos quickly without leaving this page.</span>
                </span>
              </button>
            ) : (
              <div className="shoot-option disabled" aria-disabled="true">
                <span className="shoot-option-icon holo" aria-hidden="true"><Aperture /></span>
                <span className="shoot-option-text">
                  <b>In-page camera</b>
                  <span className="small muted">Needs a secure (https) page. Use your camera app instead — it works anywhere.</span>
                </span>
              </div>
            )}
          </div>
          <div className="cap-side">
            <h3>How to take great photos</h3>
            <PhotoTips />
          </div>
        </div>
      )}
      {note && <div className="info-box small" role="status">{note}</div>}
      {count > 0 && !stream && <PhotoUploadForm spaceId={spaceId} set={set} source={usedInPage ? "browser" : "upload"} flow={flow} />}
    </div>
  );
}
