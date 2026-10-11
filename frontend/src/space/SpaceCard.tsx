import { Cctv, Clock, Home, Images, LayoutPanelTop, MapPin } from "lucide-react";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";

import { api } from "../api/client";
import type { Space, SpaceSummary } from "../api/types";
import { TwinScene } from "../components/brand";
import { iconFor, SPACE_TYPE_ICON } from "../components/icons";
import { Chip, Skeleton } from "../components/ui";
import { fmtAgo, plural, SPACE_TYPE_LABEL } from "../lib/format";
import { seedArt } from "../theme/art";

export interface CardInfo {
  summary: SpaceSummary;
  /** cameras whose stream is running right now */
  live: number;
}

const TTL_MS = 20_000;
const MAX_PARALLEL = 4;
const cache = new Map<string, { at: number; p: Promise<CardInfo> }>();
const waiting: (() => void)[] = [];
let running = 0;

/** Runs at most MAX_PARALLEL card loads at a time, so a long list does not flood the API. */
function limited<T>(fn: () => Promise<T>): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const run = () => {
      running += 1;
      fn().then(resolve, reject).finally(() => {
        running -= 1;
        waiting.shift()?.();
      });
    };
    if (running < MAX_PARALLEL) run();
    else waiting.push(run);
  });
}

async function loadCard(spaceId: string): Promise<CardInfo> {
  const summary = await api.get<SpaceSummary>(`/spaces/${spaceId}/summary`);
  let live = 0;
  if (summary.cameras > 0) {
    // stream state lives on the camera list (no layouts involved); only asked for spaces that have cameras
    const cams = await api.get<{ stream?: { state?: string } | null }[]>(`/spaces/${spaceId}/cameras`).catch(() => []);
    live = cams.filter((c) => c.stream?.state === "running").length;
  }
  return { summary, live };
}

/** Summary counts for a space card (cached for 20 s, at most four requests in flight). */
export function useCardInfo(spaceId: string): { info: CardInfo | null; failed: boolean } {
  const [state, setState] = useState<{ info: CardInfo | null; failed: boolean }>({ info: null, failed: false });
  useEffect(() => {
    let alive = true;
    let entry = cache.get(spaceId);
    if (!entry || Date.now() - entry.at > TTL_MS) {
      entry = { at: Date.now(), p: limited(() => loadCard(spaceId)) };
      entry.p.catch(() => cache.delete(spaceId));
      cache.set(spaceId, entry);
    }
    entry.p.then((info) => alive && setState({ info, failed: false })).catch(() => alive && setState({ info: null, failed: true }));
    return () => {
      alive = false;
    };
  }, [spaceId]);
  return state;
}

/** Status chips of a space card: twin, cameras (live ones pulse), captures. */
export function cardChips(info: CardInfo): { key: string; tone: "ok" | "warn" | "info" | "default" | "live"; label: string }[] {
  const s = info.summary;
  const chips: { key: string; tone: "ok" | "warn" | "info" | "default" | "live"; label: string }[] = [];
  const t = s.latest_twin;
  if (!t) chips.push({ key: "twin", tone: "default", label: "No twin yet" });
  else if (t.status === "published") chips.push({ key: "twin", tone: "ok", label: "Twin ready" });
  else if (t.status === "review") chips.push({ key: "twin", tone: "warn", label: "Twin needs review" });
  else if (t.status === "processing" || s.scans_in_progress > 0) chips.push({ key: "twin", tone: "info", label: "Twin processing" });
  else chips.push({ key: "twin", tone: "default", label: `Twin ${t.status}` });
  if (info.live > 0) chips.push({ key: "cams", tone: "live", label: `${plural(info.live, "camera")} live` });
  else if (s.cameras > 0) chips.push({ key: "cams", tone: "default", label: plural(s.cameras, "camera") });
  if (s.scans > 0) chips.push({ key: "scans", tone: s.scans_in_progress ? "info" : "default", label: s.scans_in_progress ? `${plural(s.scans_in_progress, "capture")} processing` : plural(s.scans, "capture") });
  if (s.options > 1) chips.push({ key: "opts", tone: "default", label: plural(s.options, "option") });
  return chips;
}

const CHIP_ICON: Record<string, typeof Cctv> = { cams: Cctv, scans: Images, opts: LayoutPanelTop };

/** A space in the grid: seeded gradient art with the type icon, name, address, status chips and last update. */
export function SpaceCard({ space, index }: { space: Space; index: number }) {
  const { info, failed } = useCardInfo(space.id);
  const art = seedArt(space.id);
  const TypeIcon = iconFor(SPACE_TYPE_ICON, space.type);
  return (
    <Link to={`/spaces/${space.id}`} className="card space-card" style={{ ["--i" as string]: index }}>
      <div className="space-card-art" style={{ background: `radial-gradient(circle at ${art.spot[0]}% ${art.spot[1]}%, rgba(255,255,255,0.34), transparent 60%), ${art.gradient}` }}>
        <TwinScene className="space-card-scene" />
        <span className="space-card-icon" aria-hidden="true"><TypeIcon /></span>
        <span className="space-card-type">{SPACE_TYPE_LABEL[space.type] ?? space.type}</span>
      </div>
      <div className="space-card-body">
        <h2 className="space-card-name">{space.name}</h2>
        <span className="space-card-addr">
          {space.is_private_home ? <Home aria-hidden="true" /> : <MapPin aria-hidden="true" />}
          {space.address || (space.is_private_home ? "Private home" : "No address yet")}
        </span>
        <div className="space-card-chips">
          {info ? cardChips(info).map((c) => {
            const Icon = CHIP_ICON[c.key];
            return c.tone === "live"
              ? <span key={c.key} className="badge live">{c.label}</span>
              : <Chip key={c.key} tone={c.tone === "default" ? undefined : c.tone} icon={Icon ? <Icon /> : undefined}>{c.label}</Chip>;
          }) : failed ? null : <><Skeleton width={86} height={26} radius={999} /><Skeleton width={72} height={26} radius={999} /></>}
        </div>
        <span className="space-card-foot"><Clock aria-hidden="true" />Updated {fmtAgo(space.updated_at)}</span>
      </div>
    </Link>
  );
}
