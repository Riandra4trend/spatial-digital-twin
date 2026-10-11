// three.js point-cloud preview for the Pipeline Lab (loaded lazily by PointCloudPreview).
import { Expand, Eye, EyeOff, Hand, Pause, Play, RotateCcw, Shrink, ZoomIn, ZoomOut } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import { PLYLoader } from "three/examples/jsm/loaders/PLYLoader.js";

import { fetchArtifact } from "../api/lab";
import type { Vec3 } from "../api/types";
import { prefersReducedMotion } from "../components/celebrate";
import { Chip, errorText, IconButton } from "../components/ui";
import { fmtInt } from "../lib/format";
import { useVizPalette } from "../theme/vizPalette";
import { pointStyle, robustBounds } from "./cloudMath";

/** Plan frame (x, y, z up) → three.js (y up). */
const toThree = (p: Vec3) => new THREE.Vector3(p[0], p[2], -p[1]);

/** Imperative viewer: renderer, camera, orbit controls; renders only while on screen. */
class CloudViewer {
  readonly renderer: THREE.WebGLRenderer;
  private scene = new THREE.Scene();
  private camera = new THREE.PerspectiveCamera(45, 1, 0.01, 1000);
  private controls: OrbitControls;
  private cloud: THREE.Points | null = null;
  private path: THREE.Group | null = null;
  private clip = new THREE.Plane(new THREE.Vector3(0, -1, 0), 1e6);
  private raf = 0;
  private last = 0;
  private onScreen = false;
  private home: { position: THREE.Vector3; target: THREE.Vector3 } | null = null;
  private io: IntersectionObserver | null = null;
  private ro: ResizeObserver | null = null;
  /** A white disc: with alphaTest it turns square point sprites into round dots. */
  private dot: THREE.CanvasTexture | null = null;

  constructor(private host: HTMLElement, onUserMove: () => void) {
    // preserveDrawingBuffer: page screenshots (and full-page captures) see the last frame instead of a blank canvas
    this.renderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: "low-power", preserveDrawingBuffer: true });
    this.renderer.setPixelRatio(Math.min(2, window.devicePixelRatio || 1));
    this.renderer.localClippingEnabled = true;
    this.renderer.domElement.className = "lab-cloud-canvas";
    host.prepend(this.renderer.domElement);
    this.controls = new OrbitControls(this.camera, this.renderer.domElement);
    this.controls.enableDamping = true;
    this.controls.dampingFactor = 0.08;
    this.controls.enableZoom = false; // the page scrolls with the wheel; zoom has buttons
    this.controls.autoRotateSpeed = 1.1;
    this.controls.addEventListener("start", onUserMove);
    this.resize();
    if (typeof ResizeObserver !== "undefined") {
      this.ro = new ResizeObserver(() => this.resize());
      this.ro.observe(host);
    }
    if (typeof IntersectionObserver !== "undefined") {
      this.io = new IntersectionObserver((e) => {
        this.onScreen = e.some((x) => x.isIntersecting);
        if (this.onScreen) this.loop();
      });
      this.io.observe(host);
    } else {
      this.onScreen = true;
      this.loop();
    }
    document.addEventListener("visibilitychange", this.loop);
  }

  private loop = () => {
    if (this.raf || !this.onScreen || document.hidden) return;
    this.last = performance.now();
    const frame = (t: number) => {
      if (!this.onScreen || document.hidden) {
        this.raf = 0;
        return;
      }
      const dt = Math.min(0.1, (t - this.last) / 1000);
      this.last = t;
      this.controls.update(dt);
      this.renderer.render(this.scene, this.camera);
      this.raf = requestAnimationFrame(frame);
    };
    this.raf = requestAnimationFrame(frame);
  };

  resize() {
    const w = Math.max(1, this.host.clientWidth);
    const h = Math.max(1, this.host.clientHeight);
    this.renderer.setSize(w, h, false);
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
    this.draw(); // resizing clears the canvas
  }

  /**
   * Renders one frame now. The loop only runs while the canvas is on screen, so every change also draws once:
   * a cloud that finishes loading off screen (or a resize, which clears the canvas) still shows a correct picture
   * when it scrolls into view or is captured in a full-page screenshot.
   */
  draw() {
    if (!this.raf) this.renderer.render(this.scene, this.camera);
  }

  private dotTexture(): THREE.CanvasTexture | null {
    if (this.dot) return this.dot;
    const c = document.createElement("canvas");
    c.width = c.height = 64;
    const g = c.getContext("2d");
    if (!g) return null;
    g.fillStyle = "#fff";
    g.beginPath();
    g.arc(32, 32, 30, 0, Math.PI * 2);
    g.fill();
    this.dot = new THREE.CanvasTexture(c);
    return this.dot;
  }

  setBackground(color: string) {
    this.scene.background = new THREE.Color(color);
    this.draw();
  }

  setAutoRotate(on: boolean) {
    this.controls.autoRotate = on;
  }

  setInteractive(on: boolean) {
    this.controls.enabled = on;
    this.renderer.domElement.style.touchAction = on ? "none" : "pan-y";
  }

  /** Hides everything above `y` (three.js y = plan height), e.g. the ceiling; null shows all. */
  setCut(y: number | null) {
    this.clip.constant = y ?? 1e6;
    this.draw();
  }

  setCloud(geometry: THREE.BufferGeometry, fallbackColor: string) {
    this.disposeCloud();
    geometry.rotateX(-Math.PI / 2); // plan z-up → three y-up: (x, y, z) → (x, z, -y)
    const position = geometry.getAttribute("position");
    const n = position.count;
    // frame the room, not the few stray points metres away (sparse structure-from-motion clouds have them)
    const robust = robustBounds(position.array as ArrayLike<number>, 0.01, 0.99);
    const box = robust ? new THREE.Box3(new THREE.Vector3(...robust.min), new THREE.Vector3(...robust.max)) : new THREE.Box3().setFromBufferAttribute(position as THREE.BufferAttribute);
    box.expandByVector(box.getSize(new THREE.Vector3()).multiplyScalar(0.04));
    const style = pointStyle(n, robust);
    const hasColor = !!geometry.getAttribute("color");
    const material = new THREE.PointsMaterial({
      size: style.size, sizeAttenuation: style.attenuate, vertexColors: hasColor,
      color: hasColor ? 0xffffff : new THREE.Color(fallbackColor), clippingPlanes: [this.clip],
      map: this.dotTexture(), alphaTest: 0.5,
    });
    this.cloud = new THREE.Points(geometry, material);
    this.scene.add(this.cloud);
    this.frame(box);
    this.draw();
  }

  setPath(points: Vec3[] | null, color: string, startColor: string) {
    if (this.path) {
      this.scene.remove(this.path);
      this.path.traverse((o) => {
        const m = o as THREE.Mesh;
        m.geometry?.dispose();
        (m.material as THREE.Material | undefined)?.dispose?.();
      });
      this.path = null;
    }
    if (!points || points.length < 2) {
      this.draw();
      return;
    }
    const v = points.map(toThree);
    const group = new THREE.Group();
    const line = new THREE.Line(new THREE.BufferGeometry().setFromPoints(v), new THREE.LineBasicMaterial({ color, transparent: true, opacity: 0.95 }));
    const dots = new THREE.Points(new THREE.BufferGeometry().setFromPoints(v),
      new THREE.PointsMaterial({ color, size: 6, sizeAttenuation: false, map: this.dotTexture(), alphaTest: 0.5 }));
    const box = new THREE.Box3().setFromPoints(v);
    const r = box.getSize(new THREE.Vector3()).length() || 1;
    const start = new THREE.Mesh(new THREE.SphereGeometry(Math.max(0.04, r * 0.012), 16, 12), new THREE.MeshBasicMaterial({ color: startColor }));
    start.position.copy(v[0]);
    group.add(line, dots, start);
    this.path = group;
    this.scene.add(group);
    if (!this.cloud) this.frame(box.expandByScalar(Math.max(0.5, r * 0.15)));
    this.draw();
  }

  /** Looks at the box from above at three-quarters. */
  private frame(box: THREE.Box3) {
    const center = box.getCenter(new THREE.Vector3());
    const radius = Math.max(0.2, box.getSize(new THREE.Vector3()).length() / 2);
    // a bit closer than the bounding sphere needs: rooms are much flatter than spheres
    const dist = (radius / Math.sin(THREE.MathUtils.degToRad(this.camera.fov / 2))) * 0.78;
    const dir = new THREE.Vector3(0.85, 0.9, 1.05).normalize();
    this.camera.position.copy(center).addScaledVector(dir, dist);
    this.camera.near = Math.max(0.005, dist / 200);
    this.camera.far = dist * 20;
    this.camera.updateProjectionMatrix();
    this.controls.target.copy(center);
    this.controls.minDistance = radius * 0.15;
    this.controls.maxDistance = radius * 6;
    this.controls.update();
    this.home = { position: this.camera.position.clone(), target: center.clone() };
  }

  zoom(factor: number) {
    const t = this.controls.target;
    const offset = this.camera.position.clone().sub(t).multiplyScalar(factor);
    const len = THREE.MathUtils.clamp(offset.length(), this.controls.minDistance, this.controls.maxDistance);
    this.camera.position.copy(t).add(offset.setLength(len));
    this.controls.update();
  }

  reset() {
    if (!this.home) return;
    this.camera.position.copy(this.home.position);
    this.controls.target.copy(this.home.target);
    this.controls.update();
  }

  private disposeCloud() {
    if (!this.cloud) return;
    this.scene.remove(this.cloud);
    this.cloud.geometry.dispose();
    (this.cloud.material as THREE.Material).dispose();
    this.cloud = null;
  }

  dispose() {
    cancelAnimationFrame(this.raf);
    this.raf = 0;
    this.onScreen = false;
    this.io?.disconnect();
    this.ro?.disconnect();
    document.removeEventListener("visibilitychange", this.loop);
    this.disposeCloud();
    this.setPath(null, "#000", "#000");
    this.dot?.dispose();
    this.controls.dispose();
    this.renderer.dispose();
    this.renderer.domElement.remove();
  }
}

export interface PointCloudCanvasProps {
  /** PLY URL (signed or data:); null shows only the camera path. */
  url: string | null;
  count?: number | null;
  /** Camera path in the same frame as the cloud. */
  path?: Vec3[] | null;
  /** Plan-frame ceiling height: offers "hide ceiling" (on by default) so you can look into the room. */
  ceiling?: number | null;
  height?: number;
  label?: string;
}

/** Orbiting 3D preview of a Lab point cloud, themed, auto-rotating (off under reduced motion). */
export default function PointCloudCanvas({ url, count, path, ceiling, height = 300, label = "Point cloud" }: PointCloudCanvasProps) {
  const host = useRef<HTMLDivElement>(null);
  const viewer = useRef<CloudViewer | null>(null);
  const palette = useVizPalette();
  const [phase, setPhase] = useState<"loading" | "ready" | "error">(url ? "loading" : "ready");
  const [error, setError] = useState<string | null>(null);
  const [rotate, setRotate] = useState(() => !prefersReducedMotion());
  const [cut, setCut] = useState(true);
  const [interactive, setInteractive] = useState(() => !(typeof window !== "undefined" && window.matchMedia?.("(pointer: coarse)").matches));
  const [full, setFull] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const coarse = typeof window !== "undefined" && !!window.matchMedia?.("(pointer: coarse)").matches;

  useEffect(() => {
    if (!host.current) return;
    try {
      viewer.current = new CloudViewer(host.current, () => setRotate(false));
    } catch {
      setPhase("error");
      setError("The 3D preview needs WebGL, which is turned off in this browser.");
      return;
    }
    const onFull = () => setFull(document.fullscreenElement === host.current);
    document.addEventListener("fullscreenchange", onFull);
    return () => {
      document.removeEventListener("fullscreenchange", onFull);
      viewer.current?.dispose();
      viewer.current = null;
    };
  }, []);

  useEffect(() => {
    const v = viewer.current;
    if (!v || !url) return;
    const ctrl = new AbortController();
    setPhase("loading");
    setError(null);
    fetchArtifact(url, ctrl.signal)
      .then((res) => res.arrayBuffer())
      .then((buf) => {
        if (ctrl.signal.aborted) return;
        const geometry = new PLYLoader().parse(buf);
        if (!geometry.getAttribute("position")?.count) throw new Error("The point cloud is empty.");
        v.setCloud(geometry, palette.avatarCustomer);
        setPhase("ready");
      })
      .catch((e: Error) => {
        if (e.name === "AbortError") return;
        setPhase("error");
        setError(errorText(e));
      });
    return () => ctrl.abort();
    // palette is read once per load (the fallback colour); the background follows it below
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [url, attempt]);

  useEffect(() => viewer.current?.setBackground(palette.planBg), [palette.planBg]);
  useEffect(() => viewer.current?.setPath(path ?? null, palette.flow, palette.avatarCustomer), [path, palette.flow, palette.avatarCustomer]);
  useEffect(() => viewer.current?.setCut(cut && ceiling ? ceiling - 0.15 : null), [cut, ceiling]);
  useEffect(() => viewer.current?.setAutoRotate(rotate), [rotate]);
  useEffect(() => viewer.current?.setInteractive(interactive), [interactive]);

  const toggleFull = () => {
    if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
    else host.current?.requestFullscreen?.().catch(() => {});
  };
  const hasFullscreen = typeof document !== "undefined" && !!document.fullscreenEnabled;

  return (
    <div ref={host} className={`viz lab-cloud${full ? " full" : ""}`} style={{ height: full ? undefined : height }}
      role="group" aria-label={`${label}${count ? `, ${fmtInt(count)} points` : ""}, 3D preview`}>
      <div className="hud-tl">
        <Chip>{url ? (count ? `${fmtInt(count)} points` : label) : "Camera path"}</Chip>
      </div>
      {phase === "ready" && (
        <div className="hud-tr lab-cloud-tools">
          <IconButton size="sm" icon={rotate ? <Pause /> : <Play />} label={rotate ? "Stop turning" : "Turn slowly"} onClick={() => setRotate((r) => !r)} />
          {url && !!ceiling && (
            <IconButton size="sm" icon={cut ? <Eye /> : <EyeOff />} label={cut ? "Show the ceiling" : "Hide the ceiling"} active={!cut} onClick={() => setCut((c) => !c)} />
          )}
          <IconButton size="sm" className="lab-zoom" icon={<ZoomIn />} label="Zoom in" onClick={() => viewer.current?.zoom(0.8)} />
          <IconButton size="sm" className="lab-zoom" icon={<ZoomOut />} label="Zoom out" onClick={() => viewer.current?.zoom(1.25)} />
          <IconButton size="sm" icon={<RotateCcw />} label="Reset the view" onClick={() => viewer.current?.reset()} />
          {hasFullscreen && <IconButton size="sm" icon={full ? <Shrink /> : <Expand />} label={full ? "Exit full screen" : "Full screen"} onClick={toggleFull} />}
        </div>
      )}
      {phase === "ready" && (
        <div className="hud-bl">
          {coarse && !full ? (
            <button type="button" className={`chip lab-explore${interactive ? " holo" : ""}`} onClick={() => setInteractive((i) => !i)} aria-pressed={interactive}>
              <Hand />{interactive ? "Done exploring" : "Explore in 3D"}
            </button>
          ) : (
            <span className="lab-cloud-hint small">Drag to orbit · right-drag to pan</span>
          )}
        </div>
      )}
      {phase === "loading" && (
        <div className="lab-cloud-state" aria-busy="true" role="status">
          <span className="spin" /> Loading {count ? `${fmtInt(count)} points` : "the point cloud"}…
        </div>
      )}
      {phase === "error" && (
        <div className="lab-cloud-state error" role="alert">
          <span>{error}</span>
          {url && <button type="button" className="btn sm" onClick={() => setAttempt((a) => a + 1)}>Try again</button>}
        </div>
      )}
    </div>
  );
}
