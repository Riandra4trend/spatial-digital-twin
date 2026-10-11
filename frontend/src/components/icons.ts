import {
  Antenna,
  Box,
  Briefcase,
  Cctv,
  Coffee,
  Film,
  Hotel,
  Images,
  MonitorSmartphone,
  PartyPopper,
  Shapes,
  ShoppingBag,
  Smartphone,
  Sofa,
  UtensilsCrossed,
  Video,
  Warehouse,
  type LucideIcon,
} from "lucide-react";

import type { SpaceType } from "../api/types";

/** One icon per space type (space cards, the space header, pickers). */
export const SPACE_TYPE_ICON: Record<SpaceType, LucideIcon> = {
  cafe: Coffee,
  restaurant: UtensilsCrossed,
  retail: ShoppingBag,
  warehouse: Warehouse,
  event: PartyPopper,
  office: Briefcase,
  lobby: Hotel,
  showroom: Sofa,
  other: Shapes,
};

/** Scan kinds: phone_capture (AR app), video_upload, photo_set. */
export const SCAN_KIND_ICON: Record<string, LucideIcon> = {
  phone_capture: Smartphone,
  video_upload: Video,
  photo_set: Images,
};

/** Camera sources: prd1 (external ingest), rtsp (network URL), file (looped video), browser (laptop / phone). */
export const CAMERA_SOURCE_ICON: Record<string, LucideIcon> = {
  prd1: Antenna,
  rtsp: Cctv,
  file: Film,
  browser: MonitorSmartphone,
};

/** Looks up an icon with a fallback, e.g. `iconFor(SPACE_TYPE_ICON, space.type)`. */
export function iconFor(map: Record<string, LucideIcon>, key: string | null | undefined, fallback: LucideIcon = Box): LucideIcon {
  return (key && map[key]) || fallback;
}
