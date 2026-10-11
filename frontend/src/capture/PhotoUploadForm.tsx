import { CircleAlert, CircleCheck, Info, Trash2, TriangleAlert, Upload } from "lucide-react";
import { useState } from "react";

import { MAX_PHOTOS, uploadPhotos } from "../api/client";
import type { CaptureHints } from "../api/types";
import { fmtBytes, plural } from "../lib/format";
import { EMPTY_HINTS, parseHints } from "./hints";
import { AdvancedHints, ConsentCheck, UploadStatus } from "./parts";
import { photoAdvice } from "./photos";
import { PhotoTray, type PhotoSet } from "./PhotoTray";
import { LeaveUploadGuard, type UploadFlow } from "./useUploadFlow";

const ADVICE_BOX = { ok: "ok-box", warn: "warn-box", err: "error-box", holo: "info-box" } as const;
const ADVICE_ICON = { ok: CircleCheck, warn: TriangleAlert, err: CircleAlert, holo: Info } as const;

/**
 * Review and upload a photo set: thumbnails, coaching for the photo count, optional camera details, consent, then a
 * resumable `photo_set` upload that ends in the Pipeline Lab. The panel owns `flow`, so it can lock its own
 * inputs (dropzone, shutter) while the upload runs.
 */
export function PhotoUploadForm({ spaceId, set, source, flow }: {
  spaceId: string; set: PhotoSet; source: NonNullable<CaptureHints["source"]>; flow: UploadFlow;
}) {
  const [consent, setConsent] = useState(false);
  const [hintInput, setHintInput] = useState(EMPTY_HINTS);
  const { hints, errors } = parseHints(hintInput, source);
  const count = set.photos.length;
  const bytes = set.photos.reduce((s, p) => s + p.file.size, 0);
  const advice = photoAdvice(count);
  const phase = flow.state.phase;
  const locked = phase === "uploading" || phase === "done";
  const hasErrors = Object.keys(errors).length > 0;
  const ready = count > 0 && count <= MAX_PHOTOS && !set.problems.length && !hasErrors;
  const upload = () => flow.start(({ signal, onProgress }) => uploadPhotos(spaceId, set.photos.map((p) => p.file), { captureHints: hints, signal, onProgress }));
  const AdviceIcon = advice ? ADVICE_ICON[advice.tone] : null;
  return (
    <div className="stack photo-form">
      <div className="tray-head">
        <h3>{plural(count, "photo")}</h3>
        <span className="small muted mono">{fmtBytes(bytes)}</span>
        <span className="spacer" />
        {!locked && count > 0 && <button type="button" className="btn ghost sm" onClick={set.clear}><Trash2 />Clear all</button>}
      </div>
      {advice && AdviceIcon && (
        <div className={`${ADVICE_BOX[advice.tone]} row cap-advice`}>
          <AdviceIcon className="box-icon" aria-hidden="true" />
          <span><b>{advice.title}.</b> {advice.text}</span>
        </div>
      )}
      <PhotoTray set={set} disabled={locked} />
      {set.problems.length > 0 && !locked && (
        <div className="warn-box row wrap">
          <TriangleAlert className="box-icon" aria-hidden="true" />
          <span className="grow">{set.problems.length === 1 ? "1 photo can't be used" : `${set.problems.length} photos can't be used`} — they are smaller than 480 px or larger than 60 MP.</span>
          <button type="button" className="btn sm" onClick={() => set.remove(set.problems.map((p) => p.id))}>Remove {set.problems.length === 1 ? "it" : "them"}</button>
        </div>
      )}
      <AdvancedHints value={hintInput} onChange={setHintInput} errors={errors} disabled={locked} />
      {phase === "idle" ? (
        <div className="cap-submit">
          <ConsentCheck checked={consent} onChange={setConsent} />
          <button type="button" className="btn primary lg" disabled={!ready || !consent} onClick={upload}>
            <Upload />Upload {plural(count, "photo")}
          </button>
        </div>
      ) : (
        <UploadStatus state={flow.state} anchor={flow.anchor} noun={{ one: "your photo", many: "photos" }} onPause={flow.pause} onResume={upload} />
      )}
      <LeaveUploadGuard blocker={flow.blocker} />
    </div>
  );
}
