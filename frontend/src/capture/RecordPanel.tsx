import { Circle, Square, SwitchCamera, Video, VideoOff } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import { Orbi } from "../components/brand";
import { IconButton, ProgressRing } from "../components/ui";
import { cameraCount, cameraErrorText, deviceSupport, enableMotion, keepScreenAwake, openCamera, stopStream, type Facing } from "./camera";
import { fmtClock, GOOD_RECORD_S, magnitude, MAX_RECORD_S, MIN_RECORD_S, MotionMeter, recordingGuidance, type Guidance } from "./recording";
import { useUploadFlow } from "./useUploadFlow";
import { VideoTips } from "./VideoPanel";
import { VideoUploadForm } from "./VideoUploadForm";
import { InsecureNotice, useRevealOnStart, Viewfinder } from "./Viewfinder";

type Stage = "intro" | "starting" | "ready" | "recording" | "review" | "error";

interface Recording { file: File; seconds: number }

/**
 * "Record with this device": a MediaRecorder walkthrough (WebM where possible) with a live coaching overlay
 * (clock, pace from DeviceMotion, "keep going" until 20 s), then preview and a resumable upload.
 */
export function RecordPanel({ spaceId }: { spaceId: string }) {
  const support = useState(deviceSupport)[0];
  const [stage, setStage] = useState<Stage>("intro");
  const [stream, setStream] = useState<MediaStream | null>(null);
  const [facing, setFacing] = useState<Facing>("environment");
  const [cameras, setCameras] = useState(0);
  const [error, setError] = useState<{ title: string; text: string } | null>(null);
  const [elapsed, setElapsed] = useState(0);
  const [guidance, setGuidance] = useState<Guidance | null>(null);
  const [recording, setRecording] = useState<Recording | null>(null);
  const flow = useUploadFlow();
  const video = useRef<HTMLVideoElement>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const recorder = useRef<MediaRecorder | null>(null);
  const cleanup = useRef<(() => void)[]>([]);
  const stageRef = useRef<HTMLDivElement>(null);
  useRevealOnStart(stageRef, !!stream);

  const closeCamera = useCallback(() => {
    stopStream(streamRef.current);
    streamRef.current = null;
    setStream(null);
  }, []);

  const releaseRecording = useCallback(() => {
    cleanup.current.splice(0).forEach((fn) => fn());
  }, []);

  useEffect(() => () => {
    if (recorder.current?.state === "recording") {
      recorder.current.ondataavailable = null;
      recorder.current.onstop = null;
      recorder.current.stop();
    }
    releaseRecording();
    stopStream(streamRef.current);
  }, [releaseRecording]);

  const start = useCallback(async (which: Facing = facing) => {
    setError(null);
    setStage("starting");
    try {
      closeCamera();
      const s = await openCamera(which);
      streamRef.current = s;
      setStream(s);
      setFacing(which);
      setStage("ready");
      cameraCount().then(setCameras);
    } catch (e) {
      setError(cameraErrorText(e));
      setStage("error");
    }
  }, [closeCamera, facing]);

  const record = useCallback(async () => {
    const s = streamRef.current;
    if (!s || !support.recorderMime) return;
    const chunks: Blob[] = [];
    let rec: MediaRecorder;
    try {
      rec = new MediaRecorder(s, { mimeType: support.recorderMime, videoBitsPerSecond: 6_000_000 });
    } catch (e) {
      setError({ title: "Recording didn't start", text: (e as Error).message });
      setStage("error");
      return;
    }
    recorder.current = rec;
    const t0 = performance.now();
    const meter = new MotionMeter();
    const onMotion = (e: DeviceMotionEvent) => meter.push({ rotationRate: magnitude(e.rotationRate), acceleration: magnitude(e.acceleration), t: e.timeStamp });
    const tick = () => {
      const sec = (performance.now() - t0) / 1000;
      setElapsed(sec);
      setGuidance(recordingGuidance(sec, meter.level()));
      if (sec >= MAX_RECORD_S && rec.state === "recording") rec.stop();
    };
    rec.ondataavailable = (e) => e.data.size && chunks.push(e.data);
    rec.onstop = () => {
      const seconds = (performance.now() - t0) / 1000;
      releaseRecording();
      const type = (rec.mimeType || support.recorderMime || "video/webm").split(";")[0];
      const ext = type === "video/mp4" ? "mp4" : "webm";
      setRecording({ file: new File(chunks, `walkthrough.${ext}`, { type, lastModified: Date.now() }), seconds });
      closeCamera();
      setStage("review");
    };
    rec.start(1000);
    setElapsed(0);
    setGuidance(recordingGuidance(0, "unknown"));
    setStage("recording");
    const timer = window.setInterval(tick, 250);
    cleanup.current.push(() => window.clearInterval(timer));
    if (await enableMotion()) {
      window.addEventListener("devicemotion", onMotion);
      cleanup.current.push(() => window.removeEventListener("devicemotion", onMotion));
    }
    const release = await keepScreenAwake();
    cleanup.current.push(release);
  }, [closeCamera, releaseRecording, support.recorderMime]);

  const stop = () => recorder.current?.state === "recording" && recorder.current.stop();

  if (!support.secure || !support.camera) return <InsecureNotice spaceId={spaceId} what="Recording" />;
  if (!support.recorderMime) {
    return (
      <div className="cap-notice">
        <span className="cap-notice-icon" aria-hidden="true"><VideoOff /></span>
        <div className="stack" style={{ gap: 8 }}>
          <h3>This browser can't record video</h3>
          <p className="muted">Record the walkthrough with your phone's camera app and upload the video instead.</p>
        </div>
      </div>
    );
  }

  if (stage === "review" && recording) {
    return (
      <VideoUploadForm spaceId={spaceId} video={recording.file} knownDuration={recording.seconds} source="browser" flow={flow}
        replaceLabel="Record again" onReplace={() => {
          flow.reset();
          setRecording(null);
          void start(facing);
        }} />
    );
  }

  if (stage === "intro" || stage === "error") {
    return (
      <div className="cap-drop-layout">
        <div className="cap-start">
          <Orbi mood={stage === "error" ? "sad" : "wave"} size={92} />
          {stage === "error" && error ? (
            <>
              <h3>{error.title}</h3>
              <p className="muted">{error.text}</p>
            </>
          ) : (
            <>
              <h3>Film a slow walkthrough</h3>
              <p className="muted">We'll open your camera, then coach your pace while you record. Nothing leaves this device until you press Upload.</p>
            </>
          )}
          <button type="button" className="btn primary lg" onClick={() => void start()}><Video />{stage === "error" ? "Try again" : "Start camera"}</button>
        </div>
        <div className="cap-side">
          <h3>How to film a great walkthrough</h3>
          <VideoTips />
        </div>
      </div>
    );
  }

  const recordingNow = stage === "recording";
  const toGood = Math.min(1, elapsed / GOOD_RECORD_S);
  return (
    <div className="record-stage" ref={stageRef}>
      <Viewfinder stream={stream} videoRef={video} className={recordingNow ? "recording" : undefined}>
        {stage === "starting" && <div className="vf-center"><span className="spin" /><span>Starting the camera…</span></div>}
        <div className="vf-top">
          {recordingNow ? <span className="vf-rec"><span className="vf-rec-dot" />REC <span className="mono">{fmtClock(elapsed)}</span></span>
            : stage === "ready" ? <span className="vf-pill">Point at the first corner, then tap record</span> : null}
          {cameras > 1 && !recordingNow && stage === "ready" && (
            <IconButton icon={<SwitchCamera />} label="Switch camera" className="vf-icon" onClick={() => void start(facing === "environment" ? "user" : "environment")} />
          )}
        </div>
        {recordingNow && guidance && <div className={`vf-guide ${guidance.tone}`} role="status" aria-live="polite">{guidance.text}</div>}
        <div className="vf-controls">
          {recordingNow ? (
            <button type="button" className="vf-shutter stop" onClick={stop} aria-label={elapsed < MIN_RECORD_S ? "Stop recording (too short so far)" : "Stop recording"}>
              <ProgressRing value={toGood} size={84} stroke={5} tone={elapsed >= GOOD_RECORD_S ? "ok" : "sunset"}><Square aria-hidden="true" /></ProgressRing>
            </button>
          ) : (
            <button type="button" className="vf-shutter rec" onClick={() => void record()} disabled={stage !== "ready"} aria-label="Start recording">
              <span className="vf-shutter-core"><Circle aria-hidden="true" /></span>
            </button>
          )}
        </div>
      </Viewfinder>
      <p className="small muted record-note">
        {recordingNow
          ? elapsed < MIN_RECORD_S ? `Keep going — at least ${MIN_RECORD_S} s is needed.` : "Stop whenever you've filmed every wall. You can watch it before uploading."
          : "Recording stays on this device until you upload it. Sound is not recorded."}
      </p>
    </div>
  );
}
