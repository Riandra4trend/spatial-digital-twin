import { useThree } from "@react-three/fiber";
import { useEffect } from "react";

import type { LibraryItem, Twin } from "../api/types";
import { Viewer3D } from "../viewer/Viewer3D";

interface OrbitLike {
  autoRotate: boolean;
  autoRotateSpeed: number;
  addEventListener: (type: string, fn: () => void) => void;
  removeEventListener: (type: string, fn: () => void) => void;
}

/** Turns the viewer's default orbit controls slowly until the user grabs them (off under reduced motion). */
function AutoOrbit({ speed = 0.55 }: { speed?: number }) {
  const controls = useThree((s) => s.controls) as unknown as Partial<OrbitLike> | null;
  useEffect(() => {
    if (!controls || !("autoRotate" in controls) || !controls.addEventListener || !controls.removeEventListener) return;
    if (window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) return;
    const c = controls as OrbitLike;
    c.autoRotate = true;
    c.autoRotateSpeed = speed;
    const stop = () => {
      c.autoRotate = false;
    };
    c.addEventListener("start", stop);
    return () => {
      c.removeEventListener("start", stop);
      c.autoRotate = false;
    };
  }, [controls, speed]);
  return null;
}

/**
 * The space overview's 3D hero (lazy chunk with three.js): the twin's clean model, plus the photoreal splats or the
 * point cloud of a scanned twin, slowly orbiting.
 */
export default function TwinPreview3D({ twin, library, onError }: { twin: Twin; library: Map<string, LibraryItem>; onError?: (msg: string) => void }) {
  const urls = twin.asset_urls || {};
  const splats = !!(urls.splat_web || urls.splat_noceiling);
  return (
    <Viewer3D layout={twin.layout} library={library} mode="orbit" assets={{ ...twin.assets, urls }} onError={onError}
      layers={{ photoreal: splats, points: !splats && !!urls.points, zones: false, violations: false, measurements: false, ceiling: false }}>
      <AutoOrbit />
    </Viewer3D>
  );
}
