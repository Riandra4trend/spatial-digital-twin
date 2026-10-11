import { ArrowRight, Box, ChevronDown, ClipboardCheck, Download, FileText, Layers, PenLine, Ruler, Share2, Sofa, SquareDashed } from "lucide-react";
import { Component, lazy, Suspense, useEffect, useRef, useState, type ReactNode, type RefObject } from "react";
import { Link } from "react-router-dom";

import { download } from "../api/client";
import type { Option, Twin } from "../api/types";
import { TwinScene } from "../components/brand";
import { Chip, Popover, StatusBadge, VizCard } from "../components/ui";
import { fmtNum } from "../lib/format";
import { useLibraryIndex } from "../lib/hooks";
import { useAuth } from "../store/auth";
import { toast } from "../store/toast";
import { seedArt } from "../theme/art";
import { TWIN_SOURCE_LABEL, TWIN_STATUS_LABEL, twinFacts } from "./overview";

const TwinPreview3D = lazy(() => import("./TwinPreview3D"));

function webglAvailable(): boolean {
  try {
    const c = document.createElement("canvas");
    return !!(c.getContext("webgl2") || c.getContext("webgl"));
  } catch {
    return false;
  }
}

/** Keeps a failing 3D preview (no WebGL, lost context, bad asset) from taking the page down. */
class PreviewBoundary extends Component<{ children: ReactNode; fallback: ReactNode }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  componentDidCatch(error: Error) {
    console.warn("3D preview unavailable:", error.message);
  }
  render() {
    return this.state.failed ? this.props.fallback : this.props.children;
  }
}

/** True once the element has been on screen (so the 3D chunk loads only when the hero is visible). */
function useSeen(ref: RefObject<Element | null>): boolean {
  const [seen, setSeen] = useState(false);
  useEffect(() => {
    const el = ref.current;
    if (!el || seen) return;
    if (typeof IntersectionObserver === "undefined") {
      setSeen(true);
      return;
    }
    const io = new IntersectionObserver((entries) => {
      if (entries.some((e) => e.isIntersecting)) {
        setSeen(true);
        io.disconnect();
      }
    }, { rootMargin: "160px" });
    io.observe(el);
    return () => io.disconnect();
  }, [ref, seen]);
  return seen;
}

/** Seeded gradient with the line-art room: shown while the 3D view loads, without WebGL, and for empty twins. */
export function HeroArt({ seed, children }: { seed: string; children?: ReactNode }) {
  const art = seedArt(seed);
  return (
    <div className="hero-art" style={{ background: `radial-gradient(circle at ${art.spot[0]}% ${art.spot[1]}%, rgba(255,255,255,0.32), transparent 58%), ${art.gradient}` }}>
      <TwinScene className="hero-art-scene" />
      {children && <div className="hero-art-note">{children}</div>}
    </div>
  );
}

function HeroViewer({ twin, seed }: { twin: Twin; seed: string }) {
  const box = useRef<HTMLDivElement>(null);
  const seen = useSeen(box);
  const [gl] = useState(webglAvailable);
  const lib = useLibraryIndex();
  const facts = twinFacts(twin);
  const art = <HeroArt seed={seed}>{facts.empty ? "Nothing drawn yet — open the editor to add walls and furniture." : null}</HeroArt>;
  return (
    <div ref={box} className="hero-3d">
      {facts.empty || !gl || !seen || !lib.data ? art : (
        <PreviewBoundary fallback={art}>
          <Suspense fallback={art}>
            <TwinPreview3D twin={twin} library={lib.data} onError={(m) => console.warn("3D preview:", m)} />
          </Suspense>
        </PreviewBoundary>
      )}
    </div>
  );
}

function ExportMenu({ twin }: { twin: Twin }) {
  const get = (fmt: "glb" | "dxf" | "pdf", name: string) => download(`/twins/${twin.id}/export/${fmt}`, name).catch(toast.error);
  return (
    <Popover role="menu" label="Export" trigger={<button type="button" className="btn"><Download />Export<ChevronDown /></button>}>
      {(close) => (
        <div className="menu">
          <div className="menu-label">Download the twin</div>
          <button type="button" className="menu-item" onClick={() => { close(); void get("glb", "twin.glb"); }}><Box />3D model (glTF .glb)</button>
          <button type="button" className="menu-item" onClick={() => { close(); void get("dxf", "twin.dxf"); }}><SquareDashed />CAD plan (DXF)</button>
          <button type="button" className="menu-item" onClick={() => { close(); void get("pdf", "twin.pdf"); }}><FileText />Dimensioned plan (PDF)</button>
        </div>
      )}
    </Popover>
  );
}

/**
 * Space overview hero: the twin in 3D (slowly orbiting; splats or points for scanned twins) with status, source and
 * dimension chips, "Open editor", and the quick actions Review scan · Export · Share.
 */
export function TwinHero({ twin, seed, editorOption, review, onShare }: {
  twin: Twin; seed: string; editorOption: Option | null; review: Twin | null; onShare?: () => void;
}) {
  const can = useAuth((s) => s.can);
  const facts = twinFacts(twin);
  const reviewing = !!review && can("scan:review");
  const editorPath = editorOption ? `/options/${editorOption.id}` : null;
  return (
    <div className="twin-hero">
      <VizCard className="twin-hero-viz" hud={{
        tl: <>
          <StatusBadge status={twin.status} label={TWIN_STATUS_LABEL[twin.status] ?? twin.status} />
          <span className="badge">Twin v{twin.version}</span>
        </>,
        tr: <Chip icon={twin.source === "scan" ? <Layers /> : <PenLine />}>{TWIN_SOURCE_LABEL[twin.source] ?? twin.source}</Chip>,
        bl: <>
          {facts.area !== null && <Chip icon={<Ruler />}><span className="mono">{fmtNum(facts.area, 1)} m²</span></Chip>}
          {facts.ceiling !== null && <Chip><span className="mono">{fmtNum(facts.ceiling, 2)} m</span>&nbsp;ceiling</Chip>}
          {facts.objects > 0 && <Chip icon={<Sofa />}><span className="mono">{facts.objects}</span>&nbsp;items</Chip>}
        </>,
        br: editorPath ? <Link className={`btn ${reviewing ? "" : "primary"}`} to={editorPath}>Open editor<ArrowRight /></Link> : undefined,
      }}>
        <HeroViewer twin={twin} seed={seed} />
      </VizCard>
      <div className="twin-hero-actions">
        {reviewing && review && (
          <Link className="btn primary" to={`/twins/${review.id}/review`}><ClipboardCheck />Review scan (v{review.version})</Link>
        )}
        {can("export") && <ExportMenu twin={twin} />}
        {onShare && <button type="button" className="btn" onClick={onShare}><Share2 />Share</button>}
        {twin.scale_source && (
          <span className="small muted twin-hero-note" title="How the real-world scale was set">Scale: {twin.scale_source.replace(/_/g, " ")}</span>
        )}
      </div>
    </div>
  );
}
