import { useEffect, useRef, useState } from "react";

import { uploadCameraVideo, type CameraFull } from "../api/cameras";
import { ErrorBox, Modal } from "../components/ui";
import { toast } from "../store/toast";
import { DeviceConnectPanel, TestPanel, VideoPicker } from "./panels";

/** Re-runs the server-side connection test of a URL or video camera. */
export function TestDialog({ camera, onClose }: { camera: CameraFull; onClose: () => void }) {
  return (
    <Modal title={`Test “${camera.name}”`} size="lg" onClose={onClose} footer={<button type="button" className="btn" onClick={onClose}>Done</button>}>
      <TestPanel camera={camera} />
    </Modal>
  );
}

/** Connect a laptop (new tab) or a phone (QR code) to a browser camera. */
export function ConnectDeviceDialog({ camera, onClose }: { camera: CameraFull; onClose: () => void }) {
  return (
    <Modal title={`Connect a device to “${camera.name}”`} size="lg" onClose={onClose} footer={<button type="button" className="btn" onClick={onClose}>Done</button>}>
      <DeviceConnectPanel camera={camera} />
    </Modal>
  );
}

/** Upload (or replace) the looped video of a video-file camera. */
export function VideoDialog({ camera, onClose, onUploaded }: { camera: CameraFull; onClose: () => void; onUploaded: (camera: CameraFull) => void }) {
  const [file, setFile] = useState<File | null>(null);
  const [progress, setProgress] = useState<number | null>(null);
  const [error, setError] = useState<unknown>(null);
  const abort = useRef<AbortController | null>(null);
  useEffect(() => () => abort.current?.abort(), []);
  const upload = async () => {
    if (!file) return;
    setError(null);
    setProgress(0);
    abort.current = new AbortController();
    try {
      const cam = await uploadCameraVideo(camera.id, file, { signal: abort.current.signal, onProgress: (s, t) => setProgress(t ? Math.min(0.999, s / t) : null) });
      toast.success(`New video for “${camera.name}” — it plays on a loop`);
      onUploaded(cam);
      onClose();
    } catch (e) {
      if ((e as Error).name !== "AbortError") setError(e);
    } finally {
      setProgress(null);
    }
  };
  const busy = progress !== null;
  return (
    <Modal title={camera.stream?.has_file ? "Replace the video" : "Upload a video"} onClose={onClose} footer={<>
      <button type="button" className="btn" onClick={onClose}>Cancel</button>
      <button type="button" className="btn primary" disabled={!file || busy} onClick={upload}>{busy && <span className="spin" />}Upload</button>
    </>}>
      <p className="muted">The video plays on a loop as if it were a CCTV camera; people in it are detected and placed on the twin.</p>
      <VideoPicker file={file} onFile={setFile} progress={progress} disabled={busy} />
      <ErrorBox error={error} />
    </Modal>
  );
}
