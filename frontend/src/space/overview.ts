import type { Option, SpaceSummary, Twin } from "../api/types";

/** The twin a space shows: the published one, else the newest (the API lists newest first). */
export function pickTwin(twins: Twin[] | null | undefined): Twin | null {
  if (!twins?.length) return null;
  return twins.find((t) => t.status === "published") ?? twins[0];
}

/** A scanned twin waiting for its review (confirm furniture and sizes, then publish). */
export function reviewTwin(twins: Twin[] | null | undefined): Twin | null {
  return twins?.find((t) => t.status === "review") ?? null;
}

export const TWIN_SOURCE_LABEL: Record<string, string> = { scan: "Scanned", manual: "Drawn", floorplan: "From a floor plan", demo: "Sample layout" };

export const TWIN_STATUS_LABEL: Record<string, string> = {
  published: "Ready", review: "Needs review", processing: "Processing", draft: "Draft", archived: "Archived",
};

export interface TwinFacts {
  /** total floor area of the rooms, m² */
  area: number | null;
  /** ceiling height, m */
  ceiling: number | null;
  rooms: number;
  objects: number;
  /** nothing drawn or detected yet */
  empty: boolean;
}

/** Headline numbers of a twin from its dimension report and layout. */
export function twinFacts(twin: Pick<Twin, "dimension_report" | "layout">): TwinFacts {
  const r = twin.dimension_report || {};
  const rooms = r.rooms ?? [];
  const area = rooms.reduce((s, rm) => s + (Number.isFinite(rm.floor_area?.value) ? rm.floor_area.value : 0), 0);
  const ceiling = Number.isFinite(r.ceiling_height) ? (r.ceiling_height as number) : Number.isFinite(rooms[0]?.height?.value) ? rooms[0].height.value : null;
  const layout = twin.layout;
  const objects = layout?.objects?.length ?? 0;
  return {
    area: area > 0 ? area : null,
    ceiling: ceiling && ceiling > 0 ? ceiling : null,
    rooms: rooms.length,
    objects,
    empty: !layout || ((layout.walls?.length ?? 0) === 0 && (layout.rooms?.length ?? 0) === 0 && objects === 0),
  };
}

/** The as-built option opens the editor on the twin itself. */
export function baselineOption(options: Option[] | null | undefined): Option | null {
  if (!options?.length) return null;
  return options.find((o) => o.is_baseline) ?? options[0];
}

export type JourneyId = "capture" | "plan" | "live" | "simulate";
export interface JourneyStep { id: JourneyId; title: string; done: boolean; status: string; cta: string }

/** "Your space journey": capture → plan options → go live → simulate, from the summary counts. */
export function journeySteps(summary: Pick<SpaceSummary, "scans" | "options" | "cameras" | "scenarios" | "latest_twin"> | null, hasTwin: boolean): JourneyStep[] {
  const s = summary ?? { scans: 0, options: 0, cameras: 0, scenarios: 0, latest_twin: null };
  const n = (count: number, one: string, many = `${one}s`) => `${count} ${count === 1 ? one : many}`;
  const twin = hasTwin || !!s.latest_twin;
  const extraOptions = Math.max(0, s.options - 1);
  return [
    {
      id: "capture", title: "Capture the space", done: twin,
      status: twin ? (s.scans ? `Twin ready · ${n(s.scans, "capture")}` : "Twin ready") : s.scans ? `${n(s.scans, "capture")} so far` : "Photos, a video or your phone",
      cta: twin ? "Add a capture" : "Start",
    },
    {
      id: "plan", title: "Plan layout options", done: extraOptions > 0,
      status: extraOptions > 0 ? `${n(s.options, "option")} to compare` : twin ? "Draw or auto-generate a layout" : "After the twin is ready",
      cta: extraOptions > 0 ? "Compare" : "Plan",
    },
    {
      id: "live", title: "Go live with cameras", done: s.cameras > 0,
      status: s.cameras > 0 ? n(s.cameras, "camera") : "CCTV, a video file or a phone",
      cta: s.cameras > 0 ? "Open" : "Connect",
    },
    {
      id: "simulate", title: "Simulate a busy day", done: s.scenarios > 0,
      status: s.scenarios > 0 ? n(s.scenarios, "scenario") : "Queues, crowding and staffing",
      cta: s.scenarios > 0 ? "Open" : "Try",
    },
  ];
}
