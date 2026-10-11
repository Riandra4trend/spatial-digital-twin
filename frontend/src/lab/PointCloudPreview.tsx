import { ChartScatter } from "lucide-react";
import { lazy, Suspense } from "react";

import type { Vec3 } from "../api/types";
import { fmtInt } from "../lib/format";
import { useInView } from "./hooks";
import type { PointCloudCanvasProps } from "./PointCloudCanvas";

// three.js and the PLY loader are a separate chunk, fetched when a preview first comes near the viewport.
const PointCloudCanvas = lazy(() => import("./PointCloudCanvas"));

function Placeholder({ count, height, busy }: { count?: number | null; height: number; busy?: boolean }) {
  return (
    <div className="viz lab-cloud lab-cloud-placeholder" style={{ height }} aria-busy={busy || undefined}>
      <div className="lab-cloud-state">
        <ChartScatter aria-hidden="true" />
        <span>{count ? `${fmtInt(count)} points` : "3D preview"}</span>
      </div>
    </div>
  );
}

/** Lazy 3D point-cloud preview (about 300 px tall): nothing heavy loads until it is about to be seen. */
export function PointCloudPreview(props: PointCloudCanvasProps & { path?: Vec3[] | null }) {
  const height = props.height ?? 300;
  const [ref, inView] = useInView<HTMLDivElement>();
  return (
    <div ref={ref} className="lab-cloud-slot" style={{ minHeight: height }}>
      {inView ? (
        <Suspense fallback={<Placeholder count={props.count} height={height} busy />}>
          <PointCloudCanvas {...props} height={height} />
        </Suspense>
      ) : (
        <Placeholder count={props.count} height={height} />
      )}
    </div>
  );
}
