import { Camera, Clapperboard, FlaskConical, Images, Smartphone, Video, type LucideIcon } from "lucide-react";

export type CaptureMethodId = "photos" | "video" | "record" | "shoot" | "app" | "samples";

export interface CaptureMethod {
  id: CaptureMethodId;
  title: string;
  /** label in the method switcher */
  short: string;
  /** the small "best for" note on the card */
  best: string;
  text: string;
  icon: LucideIcon;
  /** colour of the card's icon tile (capture.css .cap-tone-*) */
  tone: "sunset" | "amber" | "rose" | "violet" | "holo" | "mint";
  badge?: string;
}

/** The ways to capture a space, in the order the hub shows them (SPEC_DESIGN.md §5). */
export const CAPTURE_METHODS: CaptureMethod[] = [
  {
    id: "photos", short: "Photos", title: "Upload photos", best: "Quick & easy · 20–60 photos", icon: Images, tone: "sunset", badge: "Easiest",
    text: "Drop the photos you took walking around the room. JPEG, PNG or WebP.",
  },
  {
    id: "video", short: "Video", title: "Upload a video", best: "Any phone video", icon: Clapperboard, tone: "amber",
    text: "A slow walkthrough video (MP4, MOV or WebM). We pick the sharpest frames for you.",
  },
  {
    id: "record", short: "Record", title: "Record with this device", best: "Laptop or phone browser", icon: Video, tone: "rose",
    text: "Film a walkthrough right here. We coach your pace while you record.",
  },
  {
    id: "shoot", short: "Take photos", title: "Take photos with this device", best: "No app needed", icon: Camera, tone: "violet",
    text: "Snap photos with your phone or webcam, check them, then upload them in one go.",
  },
  {
    id: "app", short: "Phone app", title: "Phone app", best: "Best accuracy · AR + LiDAR", icon: Smartphone, tone: "holo",
    text: "The capture app records camera poses and depth for true-to-scale twins.",
  },
  {
    id: "samples", short: "Samples", title: "Try real sample data", best: "See it work first", icon: FlaskConical, tone: "mint",
    text: "A real office scan, walkthrough video, photos and CCTV clips — loaded in one click.",
  },
];

export function methodById(id: string | null | undefined): CaptureMethod | undefined {
  return CAPTURE_METHODS.find((m) => m.id === id);
}
