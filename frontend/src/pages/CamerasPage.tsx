import { Antenna, Cctv, Crosshair, Plus, Radio, ShieldCheck, Users } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { useLocation, useParams } from "react-router-dom";

import { camerasApi, type CameraFull } from "../api/cameras";
import { api } from "../api/client";
import type { Space } from "../api/types";
import { AddCameraWizard, CAMERA_KINDS, KindCard, type CameraKind } from "../cameras/AddCameraWizard";
import { CalibrateWizard } from "../cameras/CalibrateWizard";
import { CameraSettings } from "../cameras/CameraSettings";
import { CameraTile, type TileAction } from "../cameras/CameraTile";
import { ConnectDeviceDialog, TestDialog, VideoDialog } from "../cameras/dialogs";
import { useCameraList } from "../cameras/hooks";
import { cameraPhase, isCalibrated, toPlanCamera } from "../cameras/model";
import { SpaceShell } from "../components/SpaceShell";
import { Chip, Confirm, EmptyState, ErrorBox, Section, Skeleton, VizCard } from "../components/ui";
import { plural } from "../lib/format";
import { useAsync, useLibraryIndex } from "../lib/hooks";
import { PRIVACY_NOTE } from "../live/LiveView";
import { usePublishedLayout } from "../live/data";
import { PlanCanvas } from "../plan/PlanCanvas";
import { useAuth } from "../store/auth";
import { toast } from "../store/toast";
import "../cameras/cameras.css";

type Dialog =
  | { kind: "add"; initial?: CameraKind | null }
  | { kind: "calibrate"; queue: string[]; index: number }
  | { kind: "settings" | "test" | "video" | "device" | "remove"; camera: CameraFull };

/** Cameras of a space: live tiles, adding (CCTV, video file, this device, a phone, PRD 1), calibration and coverage. */
export default function CamerasPage() {
  const { spaceId } = useParams();
  const location = useLocation();
  const can = useAuth((s) => s.can);
  const canManage = can("camera:manage");
  const space = useAsync(() => api.get<Space>(`/spaces/${spaceId}`), [spaceId]);
  const cams = useCameraList(spaceId);
  const layout = usePublishedLayout(spaceId);
  const lib = useLibraryIndex();
  const [dialog, setDialog] = useState<Dialog | null>(null);
  const [flash, setFlash] = useState<string | null>(null);

  const list = cams.data ?? [];
  const uncalibrated = list.filter((c) => !isCalibrated(c));
  const live = list.filter((c) => cameraPhase(c).phase === "live");
  const people = live.reduce((n, c) => n + (c.stream?.people ?? 0), 0);
  const planCams = useMemo(() => list.filter((c) => c.coverage?.length).map((c) => toPlanCamera(c)), [list]);
  const byId = (id: string) => list.find((c) => c.id === id);

  // /spaces/:id/cameras#cam-<id> (from the Live page): bring that tile into view and make it glow once.
  const hashId = location.hash.startsWith("#cam-") ? location.hash.slice(5) : null;
  const ready = !!cams.data;
  useEffect(() => {
    if (!hashId || !ready) return;
    const el = document.getElementById(`cam-${hashId}`);
    if (!el) return;
    el.scrollIntoView({ block: "center", behavior: "smooth" });
    setFlash(hashId);
    const t = setTimeout(() => setFlash(null), 2400);
    return () => clearTimeout(t);
  }, [hashId, ready]);

  const onAction = (action: TileAction, camera: CameraFull) => {
    if (action === "calibrate") setDialog({ kind: "calibrate", queue: [camera.id], index: 0 });
    else setDialog({ kind: action, camera });
  };
  const calibrateNext = (updated?: CameraFull) => {
    if (updated) cams.upsert(updated);
    if (dialog?.kind !== "calibrate") return setDialog(null);
    const next = dialog.index + 1;
    setDialog(next < dialog.queue.length ? { ...dialog, index: next } : null);
    if (next >= dialog.queue.length) cams.reload();
  };

  if (space.error) return <div className="page"><ErrorBox error={space.error} retry={space.reload} /></div>;
  const id = spaceId!;
  const calibCamera = dialog?.kind === "calibrate" ? byId(dialog.queue[dialog.index]) : undefined;

  return (
    <SpaceShell space={space.data} active="cameras" actions={canManage && list.length > 0 ? <>
      {uncalibrated.length > 0 && (
        <button type="button" className="btn" onClick={() => setDialog({ kind: "calibrate", queue: uncalibrated.map((c) => c.id), index: 0 })}>
          <Crosshair />Calibrate all
        </button>
      )}
      <button type="button" className="btn primary" onClick={() => setDialog({ kind: "add" })}><Plus />Add camera</button>
    </> : undefined}>
      {cams.loading ? (
        <div className="cam-grid" aria-busy="true">
          {[0, 1, 2].map((i) => <div key={i} className="cam-skel skeleton" />)}
        </div>
      ) : cams.error && !cams.data ? (
        <ErrorBox error={cams.error} retry={cams.reload} />
      ) : list.length === 0 ? (
        <Section className="cams-empty">
          <EmptyState art="camera" title="No cameras yet — connect CCTV, a video file, or just your phone.">
            {canManage ? "Pick how this camera sees the room. People it sees appear on the twin as anonymous dots — images never leave your server."
              : "A manager or technician can connect cameras here. People they see appear on the twin as anonymous dots."}
          </EmptyState>
          {canManage && (
            <>
              <div className="kind-grid">{CAMERA_KINDS.map((k) => <KindCard key={k.id} kind={k} onPick={() => setDialog({ kind: "add", initial: k.id })} />)}</div>
              <button type="button" className="btn ghost sm cams-prd1" onClick={() => setDialog({ kind: "add", initial: "prd1" })}>
                <Antenna />Connect a PRD 1 feed instead (advanced)
              </button>
            </>
          )}
        </Section>
      ) : (
        <>
          <div className="cams-summary cluster" aria-live="polite">
            <Chip tone={live.length ? "ok" : "default"} icon={<Radio />}>{live.length ? `${live.length} of ${plural(list.length, "camera")} live` : `${plural(list.length, "camera")} · none live`}</Chip>
            {live.length > 0 && <Chip tone={people ? "sunset" : "default"} icon={<Users />}>{people ? `${plural(people, "person", "people")} in view` : "Nobody in view right now"}</Chip>}
            {uncalibrated.length > 0 && (
              canManage
                ? <button type="button" className="chip warn chip-btn" onClick={() => setDialog({ kind: "calibrate", queue: uncalibrated.map((c) => c.id), index: 0 })}>
                  <Crosshair />{plural(uncalibrated.length, "camera")} {uncalibrated.length === 1 ? "needs" : "need"} calibration
                </button>
                : <Chip tone="warn" icon={<Crosshair />}>{plural(uncalibrated.length, "camera")} not calibrated yet</Chip>
            )}
          </div>
          <div className="cam-grid">
            {list.map((c, i) => (
              <div key={c.id} className="cam-cell" style={{ ["--i" as string]: i }}>
                <CameraTile camera={c} canManage={canManage} onAction={onAction} onChanged={cams.upsert} highlight={flash === c.id} />
              </div>
            ))}
          </div>
          <Section title="Where your cameras look" subtitle={planCams.length ? "Each calibrated camera’s view of the floor. People inside these areas appear on the twin." : undefined}>
            {layout.loading && !layout.data ? <Skeleton height={340} radius={22} />
              : !layout.data ? (
                <p className="muted"><Cctv className="inline-icon" />Publish a twin for this space to see the cameras on its plan.</p>
              ) : !planCams.length ? (
                <p className="muted"><Crosshair className="inline-icon" />Calibrate a camera to see what it covers on the plan.</p>
              ) : (
                <VizCard className="cams-coverage" hud={{ tl: <span className="badge"><Cctv />{plural(planCams.length, "camera")} on the plan</span> }}>
                  <PlanCanvas layout={layout.data} library={lib.data} showLabels cameras={planCams}
                    onCameraClick={(cid) => document.getElementById(`cam-${cid}`)?.scrollIntoView({ block: "center", behavior: "smooth" })} />
                </VizCard>
              )}
          </Section>
          <p className="cams-privacy"><ShieldCheck />{PRIVACY_NOTE}</p>
        </>
      )}

      {dialog?.kind === "add" && (
        <AddCameraWizard spaceId={id} initialKind={dialog.initial} onClose={() => { setDialog(null); cams.reload(); }}
          onCreated={cams.upsert} onCalibrate={(c) => setDialog({ kind: "calibrate", queue: [c.id], index: 0 })} />
      )}
      {dialog?.kind === "calibrate" && calibCamera && (
        <CalibrateWizard key={calibCamera.id} camera={calibCamera} layout={layout.data ?? null}
          queue={{ index: dialog.index, total: dialog.queue.length }} onClose={() => calibrateNext()} onDone={calibrateNext} />
      )}
      {dialog?.kind === "settings" && (
        <CameraSettings camera={dialog.camera} privateHome={space.data?.is_private_home} onClose={() => setDialog(null)} onSaved={cams.upsert} />
      )}
      {dialog?.kind === "test" && <TestDialog camera={dialog.camera} onClose={() => { setDialog(null); cams.reload(); }} />}
      {dialog?.kind === "device" && <ConnectDeviceDialog camera={dialog.camera} onClose={() => { setDialog(null); cams.reload(); }} />}
      {dialog?.kind === "video" && <VideoDialog camera={dialog.camera} onClose={() => setDialog(null)} onUploaded={cams.upsert} />}
      {dialog?.kind === "remove" && (
        <Confirm danger title="Remove camera" confirmLabel="Remove"
          text={<>Remove “{dialog.camera.name}”? Its stream stops and its calibration{dialog.camera.source === "file" ? " and video are" : " is"} deleted. People it saw stay in the recorded history.</>}
          onClose={() => setDialog(null)}
          onConfirm={async () => {
            await camerasApi.remove(dialog.camera.id);
            cams.drop(dialog.camera.id);
            toast.success(`Removed “${dialog.camera.name}”`);
          }} />
      )}
    </SpaceShell>
  );
}
