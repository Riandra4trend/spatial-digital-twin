// Mirrors backend/app/schemas (layout.py, api.py). Plan coordinates: metres, z up, rotation radians CCW.
export type Vec2 = [number, number];
export type Vec3 = [number, number, number];

export type SpaceType = "cafe" | "restaurant" | "retail" | "warehouse" | "event" | "office" | "lobby" | "showroom" | "other";
export const SPACE_TYPES: SpaceType[] = ["cafe", "restaurant", "retail", "warehouse", "event", "office", "lobby", "showroom", "other"];
export type Source = "detected" | "drawn" | "imported" | "generated";

export interface Level { id: string; name: string; elevation: number; height: number }
export interface Room { id: string; level: string; name: string; polygon: Vec2[]; ceiling_height?: number | null; source?: Source; confidence?: number | null }
export interface Wall {
  id: string; level: string; a: Vec2; b: Vec2; thickness: number; height: number;
  kind: "wall" | "partition" | "glass" | "railing"; source?: Source; confidence?: number | null;
}
export interface Opening {
  id: string; wall_id: string; kind: "door" | "window" | "opening"; offset: number; width: number; height: number;
  sill: number; is_exit: boolean; is_entrance: boolean; swing: "in" | "out" | "double" | "sliding" | "none";
  source?: Source; confidence?: number | null;
}
export interface Column { id: string; level: string; center: Vec2; size: Vec2; shape: "rect" | "round"; rotation: number; height: number; source?: Source; confidence?: number | null }
export interface Stair { id: string; level: string; polygon: Vec2[]; direction: number; rise: number; steps: number; to_level?: string | null }
export type ZoneKind = "seating" | "queue" | "service" | "kitchen" | "stage" | "dance_floor" | "entrance" | "checkout" | "storage" |
  "picking" | "packing" | "office" | "meeting" | "circulation" | "standing" | "no_go" | "display" | "waiting" | "other";
export const ZONE_KINDS: ZoneKind[] = ["seating", "queue", "service", "kitchen", "stage", "dance_floor", "entrance", "checkout",
  "storage", "picking", "packing", "office", "meeting", "circulation", "standing", "no_go", "display", "waiting", "other"];
export interface Zone { id: string; level: string; name: string; kind: ZoneKind; polygon: Vec2[]; color?: string | null; standing_density?: number | null; prd1_zone_id?: string | null; updated_at?: string | null }
export type KeyPointKind = "entrance" | "exit" | "kitchen" | "counter" | "stage" | "screen" | "display" | "checkout" | "packing" | "dock" | "restroom" | "bar" | "buffet" | "registration" | "other";
export const KEYPOINT_KINDS: KeyPointKind[] = ["entrance", "exit", "kitchen", "counter", "stage", "screen", "display", "checkout", "packing", "dock", "restroom", "bar", "buffet", "registration", "other"];
export interface KeyPoint { id: string; level: string; name: string; kind: KeyPointKind; position: Vec2 }
export interface ScanBlock { points_uri?: string | null; mesh_uri?: string | null; suggested_label?: string | null; color?: string | null }
export interface LayoutObject {
  id: string; level: string; library_id: string | null; category: string; label?: string | null; position: Vec2;
  elevation: number; rotation: number; size: Vec3; shape: "box" | "round"; seats: number; source?: Source;
  confidence?: number | null; locked?: boolean; group_id?: string | null; material?: { color?: string | null } | null;
  scan_block?: ScanBlock | null; attributes?: Record<string, unknown>;
}
export interface RouteEnd { kind: "key_point" | "zone" | "category" | "object"; ref: string }
export interface RouteSpec { id: string; name: string; source: RouteEnd; target: RouteEnd }
export interface ConstraintConfig {
  min_aisle: number; door_clearance: number; exit_clearance: number; wheelchair_width: number; min_accessible_share: number;
  max_capacity?: number | null; occupant_load_m2?: number | null; enforce_occupant_load: boolean; max_exit_distance?: number | null;
  check_collisions: boolean; touch_tolerance: number; enabled: Record<string, boolean>;
}
export interface Underlay { uri: string; width_px: number; height_px: number; transform: [number, number, number, number, number, number]; opacity: number; visible: boolean }
export interface Layout {
  schema_version: number; units: "m"; space_type: SpaceType; levels: Level[]; rooms: Room[]; walls: Wall[]; openings: Opening[];
  columns: Column[]; stairs: Stair[]; zones: Zone[]; key_points: KeyPoint[]; objects: LayoutObject[]; routes: RouteSpec[];
  constraints: ConstraintConfig; materials: { floor: string; walls: string; ceiling: string }; underlay?: Underlay | null;
  metadata: Record<string, unknown>;
}

export interface Violation {
  id: string; rule: string; severity: "error" | "warning" | "info"; message: string; element_ids: string[];
  location?: Vec2 | null; measured?: number | null; required?: number | null; geometry?: Vec2[][] | null; level?: string | null;
}
export interface RouteMetric { id: string; name: string; targets: number; mean: number | null; max: number | null; min: number | null; unreachable: string[]; path: Vec2[] | null; status: string; level?: string }
export interface SightlineMetric { target_id: string; target: string; seats: number; clear: number; share: number | null; blocked: Vec2[] }
export interface Metrics {
  capacity: { seats: number; standing: number; total: number }; code_capacity: number | null;
  floor_area_m2: number; occupied_area_m2: number; free_area_m2: number; circulation_area_m2: number; m2_per_seat: number | null;
  counts: { by_category: Record<string, number>; by_library: Record<string, number>; objects: number; walls: number; doors: number; exits: number };
  routes: RouteMetric[]; sightlines: SightlineMetric[]; accessibility: Record<string, { reachable_share?: number; unreachable?: string[]; max_exit_distance?: number | null }>;
  egress: { occupants: number; evacuation_s: number; trapped?: number; exits: { exit_id: string; occupants: number; time_s: number }[]; model?: string }[];
  violations: { total: number; errors: number; warnings: number; by_rule: Record<string, number> };
}
export interface Evaluation { metrics: Metrics; violations: Violation[]; elapsed_ms?: number; version?: number }

export interface LibraryItem {
  id: string; name: string; category: string; space_types: string[]; size: Vec3; shape: "box" | "round"; seats: number;
  model: string; color: string; resizable: boolean; tags: string[]; attributes: Record<string, unknown>;
}

export type Role = "admin" | "manager" | "planner" | "designer" | "technician" | "approver" | "viewer";
export interface User { id: string; org_id: string; email: string; name: string; role: Role; is_active: boolean; created_at: string; last_login_at?: string | null }
export interface Space { id: string; org_id: string; name: string; type: SpaceType; address?: string | null; timezone: string; area_m2?: number | null; is_private_home: boolean; prd1_site_id?: string | null; settings: Record<string, unknown>; created_at: string; updated_at: string }
export interface Twin {
  id: string; space_id: string; version: number; status: "draft" | "processing" | "review" | "published" | "archived";
  source: string; layout: Layout; dimension_report: DimensionReport; scale_source?: string | null; scale_factor: number;
  published_at?: string | null; created_at: string; updated_at: string; assets: Record<string, unknown>; asset_urls: Record<string, string>;
}
export interface DimValue { value: number; unit: string; confidence: number; verify: boolean; tolerance: number }
export interface DimensionReport {
  scale_source?: string; expected_error?: number; rooms?: { id: string; name: string; length: DimValue; width: DimValue; height: DimValue; floor_area: DimValue; perimeter: DimValue }[];
  openings?: { id: string; kind: string; is_exit: boolean; width: DimValue; height: DimValue }[];
  objects?: { id: string; category: string; label?: string | null; width: DimValue; depth: DimValue; height: DimValue }[];
  needs_verification?: number; auto_converted_share?: number | null; ceiling_height?: number; geometry_confidence?: number;
  quality?: { score: number } | null;
}
export interface TwinObject {
  id: string; object_key: string; category: string; library_id: string | null; label: string | null;
  pose: { x: number; y: number; z?: number; rotation: number; level?: string }; size: Vec3; shape: "box" | "round";
  confidence: number; size_confidence: number; source: string; status: "pending" | "confirmed" | "corrected" | "rejected";
  detection: Record<string, any>; crops: string[]; crop_urls: string[]; verify: boolean;
}
export interface Option {
  id: string; twin_id: string; space_id: string; parent_option_id: string | null; name: string; notes: string | null;
  status: "draft" | "proposed" | "approved" | "rejected" | "archived"; is_baseline: boolean; is_temporary: boolean; version: number;
  metrics: { capacity: Metrics["capacity"]; free_area_m2: number; floor_area_m2: number; violations: Metrics["violations"] } | null;
  created_at: string; updated_at: string; layout?: Layout;
}
export interface OptionVersion { id: string; option_id: string; version: number; message: string | null; created_by: string | null; created_at: string }
export interface Comment { id: string; option_id: string; user_id: string | null; guest_name: string | null; body: string; anchor: { x?: number; y?: number; object_id?: string } | null; resolved: boolean; created_at: string; author: string | null }
export interface Diff {
  objects: { added: string[]; removed: string[]; moved: { id: string; from: Vec2; to: Vec2; distance: number }[]; rotated: { id: string }[]; resized: { id: string }[]; changed: string[] };
  summary: { added: number; removed: number; moved: number; rotated: number; resized: number; changed: number; architecture_changes: number };
}
/** Scan kinds: AR capture bundle from the phone app, a plain video (uploaded or recorded in the browser), photos. */
export type ScanKind = "phone_capture" | "video_upload" | "photo_set";
export type ScanStatus = "uploading" | "queued" | "processing" | "cancelling" | "review" | "done" | "failed" | "cancelled";
/** What the uploader knows about the camera; the API stores it in `scan.manifest.capture_hints`. */
export interface CaptureHints {
  /** horizontal field of view across the long side, 30–120° */
  hfov_deg?: number;
  /** how high the camera was held, 0.3–3 m (scale prior for photos and plain video) */
  camera_height_m?: number;
  source?: "upload" | "browser" | "sample";
}
export type LabVerdictLevel = "works" | "partial" | "failed";
/** Pipeline Lab verdict summary on scan lists (`quality.lab.verdict` trimmed by the API; score 0–100). */
export interface LabVerdictSummary { level: LabVerdictLevel; headline: string; score: number }
export interface Scan {
  id: string; space_id: string; twin_id: string | null; kind: ScanKind | (string & {}); status: ScanStatus | (string & {});
  stage: string | null; progress: number;
  quality: Record<string, any>; error: string | null; level_id: string; scale_reference: Record<string, unknown> | null;
  created_at: string; completed_at: string | null; data_deleted_at: string | null;
  lab_verdict?: LabVerdictSummary | null;
}
/** Resumable upload state: bytes the server holds per declared file. */
export interface UploadSession { chunk_size: number; files: { name: string; size: number; received: number }[] }
export interface ScanCreated { scan: Scan; upload: UploadSession }
/** `GET /spaces/{id}/summary`: counts for cards and the space overview (no layouts). */
export interface SpaceSummary {
  space: Space;
  latest_twin: { id: string; version: number; status: Twin["status"]; source: string } | null;
  twins: number; scans: number; scans_in_progress: number; options: number; scenarios: number; cameras: number;
}
export interface Job { id: string; kind: string; status: string; progress: number; stage: string | null; message: string | null; error: string | null; result: Record<string, any> | null; created_at: string; started_at: string | null; finished_at: string | null }
export interface ShareLink { id: string; space_id: string; twin_id: string | null; option_ids: string[]; permission: "view" | "comment"; label: string | null; token_hint: string; expires_at: string; revoked_at: string | null; access_count: number; last_access_at: string | null; created_at: string; url: string | null }
export interface KpiRange { min: number | null; p10: number | null; median: number | null; mean: number | null; p90: number | null; max: number | null; unit?: string; label?: string; higher_is_better?: boolean | null; description?: string }
export interface Scenario { id: string; space_id: string; option_id: string; name: string; template: string; config: Record<string, any>; baseline_scenario_id: string | null; created_at: string; updated_at: string }
export interface SimulationRun {
  id: string; scenario_id: string; option_id: string; option_version: number; status: string; progress: number; seeds: number;
  results: (Record<string, any> & { kpis?: Record<string, KpiRange> }) | null; calibration: Record<string, any> | null;
  summary: string | null; error: string | null; job_id: string | null; created_at: string; completed_at: string | null;
}
export interface SimTemplate { id: string; name: string; description: string; space_types: string[]; defaults: Record<string, any> }
export interface Camera { id: string; space_id: string; name: string; source: "prd1" | "rtsp" | "file" | "browser"; external_id: string | null; level_id: string; image_size: [number, number] | null; calibration: Record<string, any> | null; status: string; created_at: string }
export interface Avatar { id: string; x: number; y: number; vx: number; vy: number; role: "customer" | "employee" | "unknown"; cameras: number; level: string }
export interface HeatGrid { origin: Vec2; cell: number; cols: number; rows: number; values: number[]; max?: number }
export interface LiveSnapshot {
  type: "live"; space_id: string; t: number; avatars: Avatar[]; counts: { total: number; customers: number; employees: number };
  queues: { zone_id: string; name: string; length: number; line: Vec2[] }[]; occupied: { object_id: string; persons: number; seats: number }[];
  alerts: { id: string; kind: string; message: string; severity: string; x: number | null; y: number | null; t: string }[];
  heat: HeatGrid | null; latency_ms: number | null; stale: boolean;
}
