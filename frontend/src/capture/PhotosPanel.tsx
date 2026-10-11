import { Footprints, Hand, ImagePlus, Lightbulb, Plus, Users } from "lucide-react";
import { useState } from "react";

import { Dropzone } from "../components/ui";
import { Tip } from "./parts";
import { PHOTO_ACCEPT, sortingMessage } from "./photos";
import { PhotoUploadForm } from "./PhotoUploadForm";
import { usePhotoSet } from "./PhotoTray";
import { uploadLocked, useUploadFlow } from "./useUploadFlow";

export function PhotoTips() {
  return (
    <ul className="cap-tips">
      <Tip icon={<Footprints />} title="Walk around the room">Take a photo every step or two, so each one overlaps the last by about two thirds.</Tip>
      <Tip icon={<Hand />} title="Hold steady">Sharp photos beat many photos — stand still for each one.</Tip>
      <Tip icon={<Lightbulb />} title="Keep it bright">Turn the lights on and avoid shooting straight into windows.</Tip>
      <Tip icon={<Users />} title="Fewer people is better">People are blurred automatically, but an empty room gives the cleanest twin.</Tip>
    </ul>
  );
}

/** "Upload photos": drag and drop or pick JPEG/PNG/WebP photos, review them, upload as a photo set. */
export function PhotosPanel({ spaceId }: { spaceId: string }) {
  const set = usePhotoSet();
  const flow = useUploadFlow();
  const [note, setNote] = useState<string | null>(null);
  const locked = uploadLocked(flow);
  const onFiles = (files: File[]) => setNote(sortingMessage(set.add(files)));
  return (
    <div className="stack">
      {set.photos.length === 0 ? (
        <div className="cap-drop-layout">
          <Dropzone accept={PHOTO_ACCEPT} multiple onFiles={onFiles} className="cap-drop">
            <span className="dropzone-icon"><ImagePlus /></span>
            <b>Drop your photos here</b>
            <span className="small">or click to choose · JPEG, PNG or WebP · up&nbsp;to&nbsp;600&nbsp;photos</span>
          </Dropzone>
          <div className="cap-side">
            <h3>How to take great photos</h3>
            <PhotoTips />
          </div>
        </div>
      ) : (
        <Dropzone accept={PHOTO_ACCEPT} multiple onFiles={onFiles} className="cap-drop compact" disabled={locked}>
          <Plus aria-hidden="true" /><b>Add more photos</b><span className="small">drop or click</span>
        </Dropzone>
      )}
      {note && <div className="info-box small" role="status">{note}</div>}
      {set.photos.length > 0 && <PhotoUploadForm spaceId={spaceId} set={set} source="upload" flow={flow} />}
    </div>
  );
}
