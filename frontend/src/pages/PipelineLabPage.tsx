import { ArrowRight, Box, ChevronsDownUp, ChevronsUpDown, Cpu, FlaskConical, House } from "lucide-react";
import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useLocation, useParams } from "react-router-dom";

import { api, ApiError } from "../api/client";
import { cancelScan, retryScan, type LabStage } from "../api/lab";
import type { Space } from "../api/types";
import { Orbi } from "../components/brand";
import { celebrate, prefersReducedMotion } from "../components/celebrate";
import { iconFor, SCAN_KIND_ICON } from "../components/icons";
import { EmptyState, ErrorBox, PageHeader, Section, Skeleton, StatusBadge, useDocumentTitle } from "../components/ui";
import { LabContext, type LabView } from "../lab/context";
import type { LabMockState } from "../lab/fixtures";
import { useLab, useNow, type LabMock } from "../lab/hooks";
import { Lightbox, type LightboxItem } from "../lab/Lightbox";
import {
  artifactUrl, buildReport, capabilityItems, captureTitle, defaultExpanded, duration, isActive, labRevision, reportFileName,
  runSeconds,
} from "../lab/model";
import { RunOverview } from "../lab/RunOverview";
import { StageTimeline } from "../lab/StageTimeline";
import { VerdictHero, type HeroActions } from "../lab/VerdictHero";
import "../lab/lab.css";
import { useAsync } from "../lib/hooks";
import { fmtAgo } from "../lib/format";
import { useAuth } from "../store/auth";
import { toast } from "../store/toast";

const MOCK_STATES: LabMockState[] = ["works", "partial", "failed", "processing"];

/** `?mock=works|partial|failed|processing` (`&play=1` animates a run): fixtures instead of the API, development builds only. */
function useMock(): LabMock | null {
  const { search } = useLocation();
  return useMemo(() => {
    if (!import.meta.env.DEV) return null;
    const q = new URLSearchParams(search);
    const state = q.get("mock");
    return state && (MOCK_STATES as string[]).includes(state) ? { state: state as LabMockState, play: q.get("play") === "1" } : null;
  }, [search]);
}

const STATUS_LABEL: Record<string, string> = {
  works: "works", partial: "partly works", failed: "failed", review: "processed", processing: "processing", queued: "queued",
  uploading: "uploading", cancelling: "cancelling", cancelled: "cancelled",
};

function downloadJson(data: unknown, name: string) {
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 10_000);
}

function LabSkeleton({ crumbs }: { crumbs: { label: string; to?: string }[] }) {
  return (
    <div className="page lab-page" aria-busy="true">
      <PageHeader crumbs={crumbs} icon={<FlaskConical />} title={<Skeleton width={240} height={28} />} subtitle={<Skeleton width={300} height={14} />} />
      <div className="card hero lab-hero lab-hero-skeleton">
        <Skeleton width={104} height={104} radius={999} />
        <div className="stack grow">
          <Skeleton width={120} height={24} radius={999} />
          <Skeleton width="70%" height={26} />
          <Skeleton width="45%" height={14} />
        </div>
      </div>
      <div className="lab-layout">
        <div className="stack">
          {Array.from({ length: 6 }, (_, i) => (
            <div key={i} className="row lab-skel-row">
              <Skeleton width={44} height={44} radius={999} />
              <Skeleton height={64} radius={16} className="grow" />
            </div>
          ))}
        </div>
        <Skeleton height={220} radius={16} />
      </div>
    </div>
  );
}

/** Pipeline Lab: every processing stage of a capture with its real intermediate results, ending in an honest verdict. */
export default function PipelineLabPage() {
  const { scanId } = useParams();
  const mock = useMock();
  const { lab, error, stale, fallback, reload } = useLab(scanId, mock);
  const spaceId = lab?.scan.space_id;
  const space = useAsync<Space | null>(() => (spaceId && !mock ? api.get<Space>(`/spaces/${spaceId}`) : Promise.resolve(null)), [spaceId, !!mock]);
  const can = useAuth((s) => s.can);
  const active = isActive(lab);
  const now = useNow(active, 1000);
  const run = lab?.run_id ?? lab?.started_at ?? "";
  const title = lab ? captureTitle(lab.input, lab.scan.kind) : null;
  useDocumentTitle(title ? `Pipeline Lab · ${title}` : "Pipeline Lab");

  // stage cards: open by default per defaultExpanded(), the user's choice wins; a new run starts fresh
  const [overrides, setOverrides] = useState<Record<string, boolean>>({});
  useEffect(() => setOverrides({}), [scanId, run]);
  const isExpanded = useCallback((s: LabStage) => overrides[s.name] ?? defaultExpanded(s), [overrides]);
  const toggle = useCallback((s: LabStage) => setOverrides((o) => ({ ...o, [s.name]: !(o[s.name] ?? defaultExpanded(s)) })), []);
  const setAll = (open: boolean) => lab && setOverrides(Object.fromEntries(lab.stages.filter((s) => s.status !== "pending").map((s) => [s.name, open])));
  const jump = useCallback((name: string) => {
    setOverrides((o) => ({ ...o, [name]: true }));
    requestAnimationFrame(() => document.getElementById(`stage-${name}`)?.scrollIntoView({ behavior: prefersReducedMotion() ? "auto" : "smooth", block: "start" }));
  }, []);

  // every picture of the run, in pipeline order, for the lightbox
  const images = useMemo<LightboxItem[]>(() => (lab ? lab.stages.flatMap((s) => s.artifacts
    .filter((a) => a.kind === "image" && a.url)
    .map((a) => ({ key: a.key, url: artifactUrl(a, run)!, label: a.label, context: s.title, width: a.width, height: a.height }))) : []), [lab, run]);
  const [lightboxKey, setLightboxKey] = useState<string | null>(null);
  const lightboxIndex = lightboxKey ? images.findIndex((i) => i.key === lightboxKey) : -1;
  const openImage = useCallback((key: string) => setLightboxKey(key), []);

  // celebrate when a run finishes while the page is open
  const wasActive = useRef<boolean | null>(null);
  useEffect(() => {
    wasActive.current = null;
  }, [scanId]);
  useEffect(() => {
    if (!lab) return;
    const nowActive = isActive(lab);
    if (wasActive.current && !nowActive) {
      if (lab.verdict?.level === "works") {
        celebrate();
        toast.success("Your twin is ready! ✨");
      } else if (lab.verdict?.level === "partial") {
        toast.success("Your twin is ready to review; a few things need a check.");
      } else if (lab.verdict) {
        toast.info("Processing stopped. The verdict explains what to try next.");
      }
    }
    wasActive.current = nowActive;
  }, [lab]);

  const view = useMemo<LabView | null>(() => (lab ? {
    lab, rev: labRevision(lab), run, openImage, engineLink: can("audit:view") ? "/admin" : null,
  } : null), [lab, run, openImage, can]);

  const crumbs = [
    { label: "Spaces", to: "/" },
    ...(spaceId ? [{ label: space.data?.name ?? (mock ? "Demo space" : "Space"), to: mock ? "/" : `/spaces/${spaceId}` }] : []),
    { label: "Pipeline Lab" },
  ];

  if (!lab || !view) {
    if (!error) return <LabSkeleton crumbs={crumbs} />;
    const notFound = error instanceof ApiError && (error.status === 404 || error.status === 403);
    return (
      <div className="page lab-page">
        <PageHeader crumbs={crumbs} icon={<FlaskConical />} title="Pipeline Lab" />
        {!notFound && <ErrorBox error={error} retry={reload} />}
        <Section>
          <EmptyState art={<Orbi mood="sad" size={104} />}
            title={notFound ? "We couldn't find this capture" : "The Lab couldn't load"}
            actions={<Link className="btn" to="/"><House />Go to your spaces</Link>}>
            {notFound
              ? "It may have been deleted, or the link belongs to another organisation."
              : "Check your connection; we'll show every step as soon as the server answers."}
          </EmptyState>
        </Section>
      </div>
    );
  }

  const KindIcon = iconFor(SCAN_KIND_ICON, lab.input.kind ?? lab.scan.kind);
  const statusKey = lab.verdict && !active ? lab.verdict.level : lab.scan.status;
  const secs = runSeconds(lab, now);
  const started = lab.started_at ?? lab.scan.created_at;
  const canUpload = can("scan:upload");
  const actions: HeroActions = {
    canUpload,
    captureHref: mock ? "/" : `/spaces/${lab.scan.space_id}/capture`,
    onCancel: async () => {
      if (mock) {
        toast.info("Mock data: there is nothing to cancel.");
        return;
      }
      await cancelScan(lab.scan.id);
      toast.info("Stopping after the current step…");
      reload();
    },
    onRetry: async () => {
      if (mock) {
        toast.info("Mock data: there is nothing to process.");
        return;
      }
      try {
        await retryScan(lab.scan.id);
        toast.success("Processing again: watch every step below.");
        reload();
      } catch (e) {
        toast.error(e);
      }
    },
    onDownload: () => downloadJson(buildReport(lab), reportFileName(lab)),
  };
  const caps = capabilityItems(lab);

  return (
    <LabContext.Provider value={view}>
      <div className="page lab-page">
        <PageHeader crumbs={crumbs} icon={<KindIcon />}
          title={<>{title}</>}
          subtitle={
            <span className="lab-meta">
              <span className="lab-meta-in">
                <span className="lab-meta-tag"><FlaskConical aria-hidden="true" />Pipeline Lab</span>
                <span>Started {fmtAgo(started, now)}</span>
                {secs !== null && <span>{active ? "running for" : "took"} {duration(secs)}</span>}
              </span>
            </span>
          }
          actions={
            <>
              <StatusBadge status={statusKey} label={STATUS_LABEL[statusKey]} />
              {!mock && <Link className="btn sm ghost" to={`/spaces/${lab.scan.space_id}`}><House />Space</Link>}
              {lab.twin_id && !mock && <Link className="btn sm" to={`/twins/${lab.twin_id}/review`}><Box />Twin</Link>}
            </>
          } />

        {mock && (
          <div className="info-box lab-mock" role="note">
            <b>Mock data</b> (development only):
            {MOCK_STATES.map((s) => <Link key={s} to={`?mock=${s}`} aria-current={mock.state === s && !mock.play ? "page" : undefined}>{s}</Link>)}
            <Link to="?mock=processing&play=1" aria-current={mock.play ? "page" : undefined}>play a run</Link>
          </div>
        )}

        <VerdictHero lab={lab} now={now} stale={stale} fallback={fallback} actions={actions} />

        <div className="lab-layout">
          <section className="lab-steps" aria-labelledby="lab-steps-title">
            <div className="lab-steps-head">
              <div className="grow">
                <h2 id="lab-steps-title">Step by step</h2>
                <p>{fallback ? "This server has no Pipeline Lab yet, so only the overall progress is known."
                  : "Every stage of the pipeline, with the real pictures and numbers it produced."}</p>
              </div>
              <div className="row lab-expand">
                <button type="button" className="btn ghost sm" onClick={() => setAll(true)}><ChevronsUpDown />Open all</button>
                <button type="button" className="btn ghost sm" onClick={() => setAll(false)}><ChevronsDownUp />Close all</button>
              </div>
            </div>
            <StageTimeline lab={lab} now={now} isExpanded={isExpanded} onToggle={toggle} />
          </section>
          <aside className="lab-aside" aria-label="About this run">
            <RunOverview lab={lab} now={now} onJump={jump} />
          </aside>
        </div>

        <footer className="card lab-engine" aria-label="Engine">
          <span className="lab-engine-icon" aria-hidden="true"><Cpu /></span>
          <p className="lab-engine-text">
            {caps.map((c, i) => (
              <Fragment key={c.key}>
                {i > 0 && <span className="lab-dot" aria-hidden="true">·</span>}
                <span className={`lab-cap ${c.tone}`}>{c.text}</span>
              </Fragment>
            ))}
          </p>
          {view.engineLink && <Link className="btn sm ghost" to={view.engineLink}>Engine room<ArrowRight /></Link>}
        </footer>

        {lightboxIndex >= 0 && (
          <Lightbox items={images} index={lightboxIndex} onIndex={(i) => setLightboxKey(images[i]?.key ?? null)} onClose={() => setLightboxKey(null)} />
        )}
      </div>
    </LabContext.Provider>
  );
}

