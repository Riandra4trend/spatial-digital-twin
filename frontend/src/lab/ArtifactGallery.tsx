import { Box, Braces, ChartColumn, ChevronRight, ImageOff, Map as MapIcon, Route } from "lucide-react";
import { useMemo, useState, type CSSProperties, type ReactNode } from "react";

import type { HistogramChartData, LabArtifact, LabObject, LabStage, PlanData, ScaleFacts, TrajectoryData } from "../api/lab";
import type { Vec3 } from "../api/types";
import { Chip, Segmented, Skeleton } from "../components/ui";
import { fmtNum, fmtPct } from "../lib/format";
import { useLabView } from "./context";
import { HistogramChart } from "./HistogramChart";
import { useArtifactJson, useElementSize } from "./hooks";
import { JsonView } from "./JsonView";
import { artifactName, artifactUrl, findArtifact, fmtSize } from "./model";
import { PlanPreview } from "./PlanPreview";
import { PointCloudPreview } from "./PointCloudPreview";
import { TrajectoryPlot } from "./TrajectoryPlot";

/** Measures its box and draws `children(width, height)` at true pixel size. */
function Sized({ height, children, label }: { height: number; children: (w: number, h: number) => ReactNode; label?: string }) {
  const [ref, size] = useElementSize<HTMLDivElement>();
  return (
    <div ref={ref} className="lab-sized" style={{ height }}>
      {size.width > 0 ? children(size.width, height) : <Skeleton height={height} radius={14} />}
      {label && <span className="visually-hidden">{label}</span>}
    </div>
  );
}

function VizFrame({ icon, title, meta, tools, children, legend }: {
  icon: ReactNode; title: ReactNode; meta?: ReactNode; tools?: ReactNode; children: ReactNode; legend?: ReactNode;
}) {
  return (
    <figure className="lab-viz">
      <div className="lab-viz-head">
        <span className="lab-viz-icon" aria-hidden="true">{icon}</span>
        <div className="lab-viz-title">
          <b>{title}</b>
          {meta && <span className="small muted">{meta}</span>}
        </div>
        {tools}
      </div>
      <div className="lab-viz-body">{children}</div>
      {legend && <figcaption className="lab-legend">{legend}</figcaption>}
    </figure>
  );
}

function LoadFailed({ error }: { error: Error }) {
  return <div className="lab-viz-empty small"><ImageOff aria-hidden="true" />{error.message}</div>;
}

// ------------------------------------------------------------------------------------------- images
function Thumb({ a, url, onOpen }: { a: LabArtifact; url: string; onOpen: () => void }) {
  const [broken, setBroken] = useState(false);
  const ar = a.width && a.height ? Math.min(3, Math.max(0.6, a.width / a.height)) : 4 / 3;
  return (
    <button type="button" className="lab-thumb" style={{ "--ar": ar } as CSSProperties} onClick={onOpen}
      aria-label={`${a.label}: open larger`} disabled={broken}>
      {broken ? (
        <span className="lab-thumb-broken"><ImageOff aria-hidden="true" />Preview no longer available</span>
      ) : (
        <img src={url} alt="" loading="lazy" decoding="async" onError={() => setBroken(true)} />
      )}
      <span className="lab-thumb-cap">{a.label}</span>
    </button>
  );
}

function ImageThumbs({ images }: { images: LabArtifact[] }) {
  const { run, openImage } = useLabView();
  return (
    <div className="lab-thumbs" role="list">
      {images.map((a) => {
        const url = artifactUrl(a, run);
        return url ? <div role="listitem" key={a.key}><Thumb a={a} url={url} onOpen={() => openImage(a.key)} /></div> : null;
      })}
    </div>
  );
}

// ------------------------------------------------------------------------------------------- camera path
function TrajectoryCard({ a }: { a: LabArtifact }) {
  const { lab, rev, run } = useLabView();
  const traj = useArtifactJson<TrajectoryData>(artifactUrl(a, run), rev);
  const planArt = findArtifact(lab.stages, "structure", "plan");
  const plan = useArtifactJson<PlanData>(planArt ? artifactUrl(planArt, run) : null, rev);
  const cloud = findArtifact(lab.stages, "fusion", "points");
  const [mode, setMode] = useState<"top" | "3d">("top");
  const d = traj.data;
  const sameFrame = !!cloud && !!d && (cloud.frame ?? "plan") === (d.frame ?? "plan");
  const path = useMemo(() => d?.cameras.map((c) => c.p as Vec3) ?? null, [d]);
  const walked = useMemo(() => {
    if (!d || d.units === "relative") return null;
    let m = 0;
    for (let i = 1; i < d.cameras.length; i++) m += Math.hypot(d.cameras[i].p[0] - d.cameras[i - 1].p[0], d.cameras[i].p[1] - d.cameras[i - 1].p[1]);
    return m;
  }, [d]);
  const n = d?.cameras.length ?? a.count ?? 0;
  const meta = [`${n} position${n === 1 ? "" : "s"}`, walked !== null ? `${fmtNum(walked, 1)} m walked` : d?.units === "relative" ? "relative units" : null]
    .filter(Boolean).join(" · ");
  return (
    <VizFrame icon={<Route />} title={a.label} meta={meta}
      tools={d && (
        <Segmented label="Camera path view" value={mode} onChange={setMode}
          options={[{ id: "top", label: "Top" }, { id: "3d", label: "3D", title: sameFrame ? "Inside the point cloud" : "The path in 3D" }]} />
      )}
      legend={d && mode === "top" && <>
        <span className="lab-key start">Start</span><span className="lab-key end">End</span>
        <span className="lab-key arrow">Where the camera looked</span>
        {d.frame !== "plan" && <span className="small muted">Levelled, before the floor was found</span>}
      </>}>
      {traj.error && !d ? <LoadFailed error={traj.error} />
        : !d ? <Skeleton height={280} radius={14} />
          : mode === "top" ? (
            <Sized height={280}>{(w, h) => <TrajectoryPlot data={d} width={w} height={h} outline={d.frame === "plan" ? plan.data?.outline : null} />}</Sized>
          ) : (
            <PointCloudPreview url={sameFrame && cloud ? artifactUrl(cloud, run) : null} count={sameFrame ? cloud?.count : null}
              path={path} height={280} label="Camera path in 3D" />
          )}
    </VizFrame>
  );
}

// ------------------------------------------------------------------------------------------- point cloud
function CloudCard({ a, stage }: { a: LabArtifact; stage: LabStage }) {
  const { lab, rev, run } = useLabView();
  const trajArt = findArtifact(lab.stages, "reconstruction", "trajectory");
  const traj = useArtifactJson<TrajectoryData>(trajArt ? artifactUrl(trajArt, run) : null, rev);
  const [showPath, setShowPath] = useState(true);
  const frame = a.frame ?? "plan";
  const sameFrame = !!traj.data && (traj.data.frame ?? "plan") === frame;
  const path = useMemo(() => (sameFrame && traj.data ? traj.data.cameras.map((c) => c.p as Vec3) : null), [sameFrame, traj.data]);
  const ceilingMetric = lab.stages.find((s) => s.name === "scale")?.metrics?.ceiling_m;
  const ceiling = frame === "plan" && typeof ceilingMetric === "number" ? ceilingMetric : null;
  return (
    <VizFrame icon={<Box />} title={a.label}
      meta={frame === "plan" ? "Metres, floor at 0" : stage.status === "done" ? "Levelled; real-world scale comes next" : null}
      tools={path && (
        <Segmented label="Camera path" value={showPath ? "on" : "off"} onChange={(v) => setShowPath(v === "on")}
          options={[{ id: "on", label: "With path" }, { id: "off", label: "Points only" }]} />
      )}>
      <PointCloudPreview url={artifactUrl(a, run)} count={a.count} path={showPath ? path : null} ceiling={ceiling} label={a.label} />
    </VizFrame>
  );
}

// ------------------------------------------------------------------------------------------- floor heights
function HistogramCard({ a }: { a: LabArtifact }) {
  const { lab, rev, run } = useLabView();
  const chart = useArtifactJson<HistogramChartData>(artifactUrl(a, run), rev);
  const factsArt = findArtifact(lab.stages, "scale", "json", "facts");
  const facts = useArtifactJson<ScaleFacts>(factsArt ? artifactUrl(factsArt, run) : null, rev);
  const camMetric = lab.stages.find((s) => s.name === "scale")?.metrics?.camera_height_m;
  const cam = facts.data?.median_camera_height_m ?? (typeof camMetric === "number" ? camMetric : null);
  return (
    <VizFrame icon={<ChartColumn />} title="Floor & ceiling, found from the points" meta={a.label}
      legend={facts.data && <>
        {facts.data.up && <span className="small muted">Up from {facts.data.up}</span>}
        {typeof facts.data.yaw_deg === "number" && <span className="small muted">Turned {fmtNum(Math.abs(facts.data.yaw_deg), 1)}° to line up with the walls</span>}
      </>}>
      {chart.error && !chart.data ? <LoadFailed error={chart.error} />
        : !chart.data ? <Skeleton height={280} radius={14} />
          : <Sized height={280}>{(w, h) => <HistogramChart chart={chart.data!} width={w} height={h} cameraHeight={cam} />}</Sized>}
    </VizFrame>
  );
}

// ------------------------------------------------------------------------------------------- plan
function PlanCard({ a, objectsArt }: { a: LabArtifact; objectsArt?: LabArtifact | null }) {
  const { rev, run } = useLabView();
  const plan = useArtifactJson<PlanData>(artifactUrl(a, run), rev);
  const objects = useArtifactJson<LabObject[]>(objectsArt ? artifactUrl(objectsArt, run) : null, rev);
  const p = plan.data;
  const withObjects = !!objectsArt;
  const kinds = (p?.openings ?? []).map((o) => o.kind);
  return (
    <VizFrame icon={<MapIcon />} title={withObjects ? "Furniture on the plan" : a.label}
      meta={p ? (p.outline_from ? `Outline from ${p.outline_from.replace(/_/g, " ")}` : null) : null}
      legend={p && <>
        <span className="lab-key wall">{p.walls.length} wall{p.walls.length === 1 ? "" : "s"}</span>
        {kinds.includes("door") && <span className="lab-key door">Door{kinds.filter((k) => k === "door").length > 1 ? "s" : ""}</span>}
        {kinds.includes("window") && <span className="lab-key window">Window{kinds.filter((k) => k === "window").length > 1 ? "s" : ""}</span>}
        {kinds.some((k) => k !== "door" && k !== "window") && <span className="lab-key opening">Open passage</span>}
        {withObjects ? objects.data && <span className="lab-key object">{objects.data.length} object{objects.data.length === 1 ? "" : "s"}</span>
          : (p.cameras?.length ?? 0) > 1 && <span className="lab-key path">Camera path</span>}
      </>}>
      {plan.error && !p ? <LoadFailed error={plan.error} />
        : !p ? <Skeleton height={300} radius={14} />
          : <Sized height={300}>{(w, h) => <PlanPreview plan={p} width={w} height={h} objects={objects.data} showCameras={!withObjects} />}</Sized>}
    </VizFrame>
  );
}

// ------------------------------------------------------------------------------------------- JSON
function ObjectsList({ rows }: { rows: LabObject[] }) {
  if (!rows.length) return <p className="small muted">No furniture was found.</p>;
  return (
    <ul className="lab-objects">
      {rows.map((o) => (
        <li key={o.key}>
          <b>{o.label || o.category}</b>
          <span className="mono small">{o.size.map((v) => fmtNum(v, 2)).join(" × ")} m</span>
          {typeof o.confidence === "number" && <Chip className="lab-conf">{fmtPct(o.confidence)} sure</Chip>}
        </li>
      ))}
    </ul>
  );
}

function FilesList({ data }: { data: { files?: { name: string; bytes: number }[] } }) {
  const files = data.files ?? [];
  const max = Math.max(1, ...files.map((f) => f.bytes));
  if (!files.length) return <p className="small muted">No files were written.</p>;
  return (
    <ul className="lab-files">
      {files.map((f) => (
        <li key={f.name}>
          <span className="mono small">{f.name}</span>
          <span className="lab-files-bar" aria-hidden="true"><span style={{ width: `${Math.max(3, (f.bytes / max) * 100)}%` }} /></span>
          <span className="mono small">{fmtSize(f.bytes)}</span>
        </li>
      ))}
    </ul>
  );
}

function JsonCard({ a, open }: { a: LabArtifact; open?: boolean }) {
  const { rev, run } = useLabView();
  const [expanded, setExpanded] = useState(!!open);
  const data = useArtifactJson<unknown>(expanded ? artifactUrl(a, run) : null, rev);
  const name = artifactName(a);
  return (
    <details className="lab-json" open={expanded} onToggle={(e) => setExpanded((e.currentTarget as HTMLDetailsElement).open)}>
      <summary>
        <Braces aria-hidden="true" />
        <span className="grow">{a.label}</span>
        {typeof a.count === "number" && <span className="small muted">{a.count} item{a.count === 1 ? "" : "s"}</span>}
        <ChevronRight className="lab-json-chev" aria-hidden="true" />
      </summary>
      <div className="lab-json-body">
        {data.error ? <LoadFailed error={data.error} />
          : data.data === null ? <Skeleton height={60} />
            : name === "objects" && Array.isArray(data.data) ? <ObjectsList rows={data.data as LabObject[]} />
              : name === "sizes" && typeof data.data === "object" ? <FilesList data={data.data as { files?: { name: string; bytes: number }[] }} />
                : <JsonView data={data.data} />}
      </div>
    </details>
  );
}

// ------------------------------------------------------------------------------------------- gallery
/**
 * Everything a stage produced: pictures as thumbnails (lightbox on click; a sideways scroller on phones), the
 * camera path, point cloud, height histogram and floor plan as live views, and JSON as collapsible panels.
 */
export function ArtifactGallery({ stage }: { stage: LabStage }) {
  const { lab } = useLabView();
  const arts = stage.artifacts.filter((a) => !!a.url);
  const images = arts.filter((a) => a.kind === "image");
  const views: ReactNode[] = [];
  for (const a of arts) {
    if (a.kind === "trajectory") views.push(<TrajectoryCard key={a.key} a={a} />);
    else if (a.kind === "points") views.push(<CloudCard key={a.key} a={a} stage={stage} />);
    else if (a.kind === "chart") views.push(<HistogramCard key={a.key} a={a} />);
    else if (a.kind === "plan") views.push(<PlanCard key={a.key} a={a} />);
  }
  // furniture: draw the detected objects on the traced plan
  const objectsArt = stage.name === "objects" ? arts.find((a) => a.kind === "json" && artifactName(a) === "objects") ?? null : null;
  const planArt = objectsArt ? findArtifact(lab.stages, "structure", "plan") : null;
  if (objectsArt && planArt) views.push(<PlanCard key="objects-plan" a={planArt} objectsArt={objectsArt} />);
  const hasHistogram = arts.some((a) => a.kind === "chart");
  const jsons = arts.filter((a) => a.kind === "json" && !(hasHistogram && artifactName(a) === "facts"));
  if (!images.length && !views.length && !jsons.length) return null;
  return (
    <div className="lab-gallery">
      {images.length > 0 && <ImageThumbs images={images} />}
      {views.length > 0 && <div className={`lab-views${views.length === 1 ? " single" : ""}`}>{views}</div>}
      {jsons.length > 0 && (
        <div className="lab-jsons">
          {jsons.map((a) => <JsonCard key={a.key} a={a} open={stage.name === "assets" || artifactName(a) === "objects"} />)}
        </div>
      )}
    </div>
  );
}
