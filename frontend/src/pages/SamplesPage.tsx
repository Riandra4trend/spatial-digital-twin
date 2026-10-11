import { Box, Download, ExternalLink, FlaskConical, RotateCw, Sparkles } from "lucide-react";
import { useMemo } from "react";

import { ApiError } from "../api/client";
import { samplesApi, systemApi, type SampleInfo } from "../api/samples";
import { Orbi } from "../components/brand";
import { EmptyState, ErrorBox, PageHeader, Skeleton } from "../components/ui";
import { useAsync } from "../lib/hooks";
import { isRecommended, isScanSample, orderSamples } from "../samples/model";
import { SampleCard } from "../samples/SampleCard";
import { useAuth } from "../store/auth";
import "../samples/samples.css";

const ENGINE_ROOM = "/admin?tab=system#engine-room";

const STEPS = [
  { icon: Download, title: "Load", text: "One click downloads the recording and converts it on this server." },
  { icon: FlaskConical, title: "Watch it work", text: "The Pipeline Lab shows every stage with real intermediate images." },
  { icon: Box, title: "Explore", text: "Open the twin, watch the cameras live and run simulations." },
];

function SkeletonGrid() {
  return (
    <div className="samples-grid" aria-busy="true" aria-label="Loading samples">
      {Array.from({ length: 3 }, (_, i) => (
        <div key={i} className="card sample-card">
          <Skeleton height={150} radius={0} />
          <div className="sample-body">
            <Skeleton width="70%" height={20} />
            <Skeleton height={12} />
            <Skeleton height={12} />
            <Skeleton width="55%" height={12} />
          </div>
        </div>
      ))}
    </div>
  );
}

/** Real sample data gallery (SPEC §4, SPEC_DESIGN §8): load a real scan, video, photos or CCTV clip with one click. */
export default function SamplesPage() {
  const can = useAuth((s) => s.can);
  const canLoad = can("space:create");
  const adminLink = can("audit:view") ? ENGINE_ROOM : null;
  const list = useAsync(() => samplesApi.list(), []);
  // Optional: only used to warn that CCTV samples need the person detector. Older servers lack the endpoint.
  const models = useAsync(() => systemApi.models().catch(() => null), []);
  const detectorMissing = useMemo(() => {
    const m = models.data;
    if (!m) return false;
    const detectors = m.filter((x) => x.id.startsWith("yolox"));
    return detectors.length > 0 && !detectors.some((x) => x.installed);
  }, [models.data]);

  const ordered = useMemo(() => orderSamples(list.data ?? []), [list.data]);
  const scans = ordered.filter(isScanSample);
  const clips = ordered.filter((s) => !isScanSample(s));
  const notFound = list.error instanceof ApiError && list.error.status === 404;

  const renderCard = (s: SampleInfo, i: number) => (
    <SampleCard key={s.id} sample={s} index={i} recommended={isRecommended(s)} canLoad={canLoad}
      detectorMissing={detectorMissing} adminLink={adminLink} onChanged={list.reload} />
  );

  return (
    <div className="page samples-page">
      <PageHeader hero title="See it work on real data" icon={<Sparkles />}
        subtitle={<>Real recordings, real results: a Kinect scan of an office at TU Munich — also as a plain video and as photos — and CCTV clips with people walking, from Intel's CC BY samples. Load one and watch this server turn it into a twin.</>} />

      <ol className="how-steps" aria-label="How it works">
        {STEPS.map(({ icon: Icon, title, text }, i) => (
          <li key={title} className="how-step">
            <span className="how-num" aria-hidden="true">{i + 1}</span>
            <div>
              <b><Icon aria-hidden="true" />{title}</b>
              <span>{text}</span>
            </div>
          </li>
        ))}
      </ol>

      {!list.data && list.loading ? <SkeletonGrid />
        : !list.data && notFound ? (
          <div className="card">
            <EmptyState art={<Orbi mood="curious" size={96} />} title="Samples aren't set up on this server yet"
              actions={<button type="button" className="btn" onClick={list.reload}><RotateCw />Check again</button>}>
              This server doesn't offer the sample gallery yet. Once the backend is updated, the real scan, video, photos and CCTV clips appear here.
            </EmptyState>
          </div>
        ) : !list.data ? (
          <ErrorBox error={list.error ?? new Error("Could not load the samples.")} retry={list.reload} />
        ) : !ordered.length ? (
          <div className="card">
            <EmptyState art="photos" title="No samples available">This server has no sample data configured.</EmptyState>
          </div>
        ) : (
          <>
            {list.error && <ErrorBox error={list.error} retry={list.reload} />}
            {!canLoad && <div className="info-box small">You can look around — loading a sample needs a manager or admin account.</div>}
            {scans.length > 0 && (
              <section className="samples-group" aria-labelledby="samples-scans">
                <div className="samples-group-head">
                  <h2 id="samples-scans">One real office, three ways to capture it</h2>
                  <p>The same room as a depth-camera scan, a plain walkthrough video and a handful of photos. Compare what each one reconstructs — the camera path is checked against motion-capture ground truth.</p>
                </div>
                <div className="samples-grid stagger">{scans.map(renderCard)}</div>
              </section>
            )}
            {clips.length > 0 && (
              <section className="samples-group" aria-labelledby="samples-clips">
                <div className="samples-group-head">
                  <h2 id="samples-clips">CCTV with real people</h2>
                  <p>Clips that loop as virtual cameras, so people show up as anonymous dots on the twin — the same path a real IP camera takes.</p>
                </div>
                <div className="samples-grid stagger">{clips.map(renderCard)}</div>
              </section>
            )}
            <p className="samples-credits">
              Sample data: TUM RGB-D benchmark (Sturm et al., IROS 2012) and Intel IoT Devkit sample videos, both licensed{" "}
              <a href="https://creativecommons.org/licenses/by/4.0/" target="_blank" rel="noreferrer noopener">CC BY 4.0<ExternalLink /></a>.
              Each card lists its full attribution.
            </p>
          </>
        )}
    </div>
  );
}
