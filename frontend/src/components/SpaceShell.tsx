import { Cctv, ChartNoAxesCombined, LayoutDashboard, MapPin, Radio, ScanLine, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";
import { Link, useParams } from "react-router-dom";

import type { Space } from "../api/types";
import { SPACE_TYPE_LABEL } from "../lib/format";
import { useAuth } from "../store/auth";
import { seedGradient } from "../theme/art";
import { iconFor, SPACE_TYPE_ICON } from "./icons";
import { Chip, Crumbs, Skeleton, useDocumentTitle, type Crumb } from "./ui";

export type SpaceSection = "overview" | "capture" | "cameras" | "live" | "simulation";

interface SectionDef {
  id: SpaceSection;
  label: string;
  icon: LucideIcon;
  path: string;
  /** Hidden from roles without any of these permissions (unless it is the active section). */
  perms?: string[];
}

const SECTIONS: SectionDef[] = [
  { id: "overview", label: "Overview", icon: LayoutDashboard, path: "" },
  { id: "capture", label: "Capture", icon: ScanLine, path: "/capture", perms: ["scan:upload"] },
  { id: "cameras", label: "Cameras", icon: Cctv, path: "/cameras", perms: ["camera:manage", "live:view"] },
  { id: "live", label: "Live", icon: Radio, path: "/live", perms: ["live:view"] },
  { id: "simulation", label: "Simulation", icon: ChartNoAxesCombined, path: "/simulation" },
];

/**
 * Frame for every page of one space: breadcrumbs, the space header (name, type chip, address, `actions`) and the
 * section pills Overview · Capture · Cameras · Live · Simulation (scrolling sideways on phones). Pages fetch the
 * space themselves and pass it in; while it is still loading pass `null` and a skeleton header is shown.
 * Renders the `.page` container, so `children` are the page sections.
 */
export function SpaceShell({ space, active, actions, children }: {
  space: Space | null | undefined; active: SpaceSection; actions?: ReactNode; children?: ReactNode;
}) {
  const params = useParams();
  const can = useAuth((s) => s.can);
  const spaceId = space?.id ?? params.spaceId ?? "";
  const current = SECTIONS.find((s) => s.id === active)!;
  const TypeIcon = iconFor(SPACE_TYPE_ICON, space?.type);
  useDocumentTitle(space ? (active === "overview" ? space.name : `${current.label} · ${space.name}`) : undefined);
  const crumbs: Crumb[] = [{ label: "Spaces", to: "/" }, { label: space?.name ?? "…", to: `/spaces/${spaceId}` }];
  if (active !== "overview") crumbs.push({ label: current.label });
  const sections = SECTIONS.filter((s) => s.id === active || !s.perms || s.perms.some((p) => can(p)));
  return (
    <div className="page space-shell">
      <Crumbs items={crumbs} />
      <header className="space-head">
        <div className="space-head-main">
          <div className="space-avatar" style={{ background: seedGradient(spaceId) }} aria-hidden="true"><TypeIcon /></div>
          <div className="space-title">
            {space ? <h1>{space.name}</h1> : <h1><Skeleton width={220} height={28} /></h1>}
            <div className="space-meta">
              {space ? <Chip icon={<TypeIcon />}>{SPACE_TYPE_LABEL[space.type] ?? space.type}</Chip> : <Skeleton width={90} height={24} radius={999} />}
              {space?.address && <span className="addr"><MapPin aria-hidden="true" />{space.address}</span>}
            </div>
          </div>
        </div>
        {actions && <div className="space-actions">{actions}</div>}
      </header>
      <nav className="space-nav scroll-x" aria-label="Space sections">
        {sections.map(({ id, label, icon: Icon, path }) => (
          <Link key={id} to={`/spaces/${spaceId}${path}`} className={id === active ? "active" : undefined} aria-current={id === active ? "page" : undefined}>
            <Icon />{label}
          </Link>
        ))}
      </nav>
      {children}
    </div>
  );
}
