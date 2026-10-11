import { Clapperboard, Footprints, Repeat, Smartphone, Timer } from "lucide-react";
import { useState } from "react";

import { videoUploadName } from "../api/client";
import { Dropzone } from "../components/ui";
import { toast } from "../store/toast";
import { Tip } from "./parts";
import { useUploadFlow } from "./useUploadFlow";
import { VideoUploadForm } from "./VideoUploadForm";

export const VIDEO_ACCEPT = "video/mp4,video/quicktime,video/webm,video/x-m4v,.mp4,.m4v,.mov,.webm";

export function VideoTips() {
  return (
    <ul className="cap-tips">
      <Tip icon={<Footprints />} title="Walk slowly">About half your normal pace, along the walls.</Tip>
      <Tip icon={<Repeat />} title="Go around twice">Two loops of the room give every corner from two angles.</Tip>
      <Tip icon={<Smartphone />} title="Chest height, tilted down a little">So the floor and the walls are both in view.</Tip>
      <Tip icon={<Timer />} title="20 s to 3 min">At least 5 s; a small room needs about a minute.</Tip>
    </ul>
  );
}

/** "Upload a video": one MP4/MOV/WebM walkthrough, previewed and checked before it is sent. */
export function VideoPanel({ spaceId }: { spaceId: string }) {
  const [video, setVideo] = useState<File | null>(null);
  const flow = useUploadFlow();
  const take = (files: File[]) => {
    const f = files[0];
    if (!f) return;
    if (!videoUploadName(f)) {
      toast.error(`${f.name} isn't an MP4, MOV or WebM video. Convert it to MP4 first.`);
      return;
    }
    flow.reset();
    setVideo(f);
  };
  if (video) return <VideoUploadForm spaceId={spaceId} video={video} source="upload" flow={flow} onReplace={() => setVideo(null)} />;
  return (
    <div className="cap-drop-layout">
      <Dropzone accept={VIDEO_ACCEPT} onFiles={take} className="cap-drop">
        <span className="dropzone-icon"><Clapperboard /></span>
        <b>Drop your walkthrough video</b>
        <span className="small">or click to choose · MP4, MOV or WebM · up&nbsp;to&nbsp;20&nbsp;min</span>
      </Dropzone>
      <div className="cap-side">
        <h3>How to film a great walkthrough</h3>
        <VideoTips />
      </div>
    </div>
  );
}
