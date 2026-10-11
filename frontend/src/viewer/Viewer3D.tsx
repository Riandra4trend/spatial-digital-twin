import { MapControls, OrbitControls, OrthographicCamera, PerspectiveCamera, PointerLockControls } from "@react-three/drei";
import { Canvas, useFrame, useThree, type ThreeEvent } from "@react-three/fiber";
import { forwardRef, useEffect, useImperativeHandle, useMemo, useRef, useState, type MutableRefObject, type ReactNode } from "react";
import * as THREE from "three";
import { PLYLoader } from "three/examples/jsm/loaders/PLYLoader.js";

import type { HeatGrid, Layout, LayoutObject, LibraryItem, RouteMetric, Vec2, Violation } from "../api/types";
import { bbox, pointInPolygon, wallPolygon } from "../lib/geometry";
import type { Layers, MeasureItem, ViewMode } from "../store/editor";
import { LIGHTS_3D, useVizPalette } from "../theme/vizPalette";
import { fromThree, PLAN_TO_THREE_ROTATION, toThree } from "./coords";
import { HeatLayer, LayoutScene, MeasureLines, RouteLines, ViolationPins } from "./Scene";

export interface CameraState { position: [number, number, number]; target: [number, number, number]; zoom: number }
export interface ViewerHandle { screenshot: () => string | null }

export interface ViewerProps {
  layout: Layout;
  library: Map<string, LibraryItem> | null;
  mode?: ViewMode;
  layers?: Partial<Layers>;
  selection?: string[];
  violating?: Set<string>;
  highlight?: string[];
  cutHeight?: number | null;
  assets?: Record<string, unknown> & { urls?: Record<string, string> };
  heat?: HeatGrid | null;
  routes?: RouteMetric[];
  violations?: Violation[];
  measures?: MeasureItem[];
  ghost?: { layout: Layout; colors: Map<string, string> } | null;
  diffColors?: Map<string, string>;
  focus?: Vec2 | null;
  camera?: { state: CameraState | null; onChange: (s: CameraState) => void };
  onObjectClick?: (o: LayoutObject, additive: boolean) => void;
  onPick?: (p: [number, number, number]) => void;
  onEmptyClick?: () => void;
  onError?: (msg: string) => void;
  /** Orbit mode only: slowly turn around the twin (true, or a speed; 2 ≈ 30 s per turn). Stops while dragging. */
  autoRotate?: boolean | number;
  children?: ReactNode;
}

function layoutBounds(layout: Layout): [number, number, number, number] {
  const pts: Vec2[] = [...layout.walls.flatMap((w) => [w.a, w.b]), ...layout.rooms.flatMap((r) => r.polygon), ...layout.objects.map((o) => o.position)];
  if (!pts.length) return [-5, -5, 5, 5];
  return bbox(pts);
}

function Lights({ size }: { size: number }) {
  return (
    <>
      <ambientLight intensity={0.62} />
      <hemisphereLight args={[LIGHTS_3D.sky, LIGHTS_3D.ground, 0.5]} />
      <directionalLight color={LIGHTS_3D.directional} position={[size * 0.4, size * 0.8, size * 0.3]} intensity={0.95} castShadow shadow-mapSize={[2048, 2048]}
        shadow-camera-left={-size} shadow-camera-right={size} shadow-camera-top={size} shadow-camera-bottom={-size} />
    </>
  );
}

function ClipPlane({ height }: { height: number | null }) {
  const { gl } = useThree();
  useEffect(() => {
    gl.localClippingEnabled = true;
    gl.clippingPlanes = height !== null ? [new THREE.Plane(new THREE.Vector3(0, -1, 0), height)] : [];
    return () => { gl.clippingPlanes = []; };
  }, [gl, height]);
  return null;
}

function SplatLayer({ url, transform, onError }: { url: string; transform?: number[][]; onError?: (m: string) => void }) {
  const group = useRef<THREE.Group>(null);
  useEffect(() => {
    let viewer: any = null;
    let cancelled = false;
    (async () => {
      try {
        const GS: any = await import("@mkkellogg/gaussian-splats-3d");
        if (cancelled) return;
        viewer = new GS.DropInViewer({ gpuAcceleratedSort: false, sharedMemoryForWorkers: false, dynamicScene: false });
        group.current?.add(viewer);
        await viewer.addSplatScene(url, { format: GS.SceneFormat.Splat, showLoadingUI: false, progressiveLoad: true });
      } catch (e) {
        if (!cancelled) onError?.(`Photoreal layer could not load: ${(e as Error).message}`);
      }
    })();
    return () => {
      cancelled = true;
      if (viewer) {
        group.current?.remove(viewer);
        viewer.dispose?.();
      }
    };
  }, [url, onError]);
  const m = useMemo(() => {
    const mat = new THREE.Matrix4();
    if (transform) mat.set(...(transform.flat() as [number, number, number, number, number, number, number, number, number, number, number, number, number, number, number, number]));
    return mat;
  }, [transform]);
  return (
    <group rotation={PLAN_TO_THREE_ROTATION}>
      <group matrixAutoUpdate={false} matrix={m}><group ref={group} /></group>
    </group>
  );
}

function PointLayer({ url, onError, color }: { url: string; onError?: (m: string) => void; color: string }) {
  const [geom, setGeom] = useState<THREE.BufferGeometry | null>(null);
  useEffect(() => {
    let alive = true;
    new PLYLoader().load(url, (g) => alive && setGeom(g), undefined, () => onError?.("Point cloud could not load"));
    return () => { alive = false; };
  }, [url, onError]);
  if (!geom) return null;
  return (
    <group rotation={PLAN_TO_THREE_ROTATION}>
      <points geometry={geom}>
        <pointsMaterial size={0.025} vertexColors={!!geom.getAttribute("color")} color={geom.getAttribute("color") ? undefined : color} sizeAttenuation />
      </points>
    </group>
  );
}

function CameraRig({ mode, center, size, camera, focus, autoRotate }: {
  mode: ViewMode; center: THREE.Vector3; size: number; camera?: ViewerProps["camera"]; focus?: Vec2 | null; autoRotate?: boolean | number;
}) {
  const controls = useRef<any>(null);
  const { camera: cam } = useThree();
  const applying = useRef(false);
  const focusTarget = useRef<THREE.Vector3 | null>(null);
  useEffect(() => {
    if (focus) focusTarget.current = new THREE.Vector3(...toThree(focus[0], focus[1], 0.5));
  }, [focus]);
  useEffect(() => {
    const st = camera?.state;
    if (!st || !controls.current || mode === "walk") return;
    applying.current = true;
    cam.position.set(...st.position);
    if ("zoom" in cam) (cam as THREE.OrthographicCamera).zoom = st.zoom;
    cam.updateProjectionMatrix();
    controls.current.target.set(...st.target);
    controls.current.update();
    applying.current = false;
  }, [camera?.state, cam, mode]);
  useFrame(() => {
    const c = controls.current;
    if (focusTarget.current && c?.target) {
      c.target.lerp(focusTarget.current, 0.15);
      if (c.target.distanceTo(focusTarget.current) < 0.01) focusTarget.current = null;
      c.update();
    }
  });
  const emit = () => {
    if (applying.current || !camera || !controls.current) return;
    const t = controls.current.target;
    camera.onChange({ position: [cam.position.x, cam.position.y, cam.position.z], target: [t.x, t.y, t.z], zoom: (cam as any).zoom ?? 1 });
  };
  if (mode === "plan") {
    return (
      <>
        <OrthographicCamera makeDefault position={[center.x, size * 2, center.z]} zoom={Math.max(4, 600 / size)} up={[0, 0, -1]} near={0.1} far={size * 10} />
        <MapControls ref={controls} makeDefault target={[center.x, 0, center.z]} enableRotate={false} screenSpacePanning onChange={emit} />
      </>
    );
  }
  if (mode === "walk") return null;
  return (
    <>
      {/* distance chosen so the whole floor fits the 50° field of view, seen from a 40° elevation */}
      <PerspectiveCamera makeDefault fov={50} position={[center.x + size * 0.62, size * 0.95, center.z + size * 0.95]} near={0.05} far={size * 20} />
      <OrbitControls ref={controls} makeDefault target={[center.x, 0, center.z]} enableDamping maxPolarAngle={Math.PI / 2 - 0.02} onChange={emit}
        autoRotate={!!autoRotate} autoRotateSpeed={typeof autoRotate === "number" ? autoRotate : 1.2} />
    </>
  );
}

/** First-person walk mode: WASD/arrows, mouse look (click to lock), walls block movement. */
function Walk({ layout, start }: { layout: Layout; start: THREE.Vector3 }) {
  const keys = useRef<Record<string, boolean>>({});
  const { camera } = useThree();
  const blockers = useMemo(() => layout.walls.map((w) => wallPolygon({ ...w, thickness: w.thickness + 0.5 })), [layout.walls]);
  const rooms = useMemo(() => layout.rooms.map((r) => r.polygon), [layout.rooms]);
  useEffect(() => {
    camera.position.set(start.x, 1.6, start.z);
    const down = (e: KeyboardEvent) => { keys.current[e.code] = true; };
    const up = (e: KeyboardEvent) => { keys.current[e.code] = false; };
    window.addEventListener("keydown", down);
    window.addEventListener("keyup", up);
    return () => { window.removeEventListener("keydown", down); window.removeEventListener("keyup", up); };
  }, [camera, start]);
  useFrame((_, dt) => {
    const k = keys.current;
    const speed = (k.ShiftLeft || k.ShiftRight ? 2.8 : 1.4) * Math.min(dt, 0.1);
    const fwd = new THREE.Vector3();
    camera.getWorldDirection(fwd);
    fwd.y = 0;
    fwd.normalize();
    const right = new THREE.Vector3().crossVectors(fwd, new THREE.Vector3(0, 1, 0));
    const move = new THREE.Vector3();
    if (k.KeyW || k.ArrowUp) move.add(fwd);
    if (k.KeyS || k.ArrowDown) move.sub(fwd);
    if (k.KeyD || k.ArrowRight) move.add(right);
    if (k.KeyA || k.ArrowLeft) move.sub(right);
    if (move.lengthSq() === 0) return;
    const next = camera.position.clone().add(move.normalize().multiplyScalar(speed));
    const [px, py] = fromThree(next);
    const p: Vec2 = [px, py];
    const hitsWall = blockers.some((poly) => pointInPolygon(p, poly));
    const inside = !rooms.length || rooms.some((poly) => pointInPolygon(p, poly));
    if (!hitsWall && inside) camera.position.copy(next);
  });
  return <><PerspectiveCamera makeDefault fov={70} near={0.05} far={500} /><PointerLockControls /></>;
}

function Screenshot({ handle }: { handle: MutableRefObject<() => string | null> }) {
  const { gl, scene, camera } = useThree();
  handle.current = () => {
    gl.render(scene, camera);
    return gl.domElement.toDataURL("image/png");
  };
  return null;
}

export const Viewer3D = forwardRef<ViewerHandle, ViewerProps>(function Viewer3D(props, ref) {
  const { layout, library, mode = "orbit", layers = {}, cutHeight = null, assets } = props;
  const pal = useVizPalette(); // re-read on theme changes, so the background follows light/dark
  const shot = useRef<() => string | null>(() => null);
  useImperativeHandle(ref, () => ({ screenshot: () => shot.current() }), []);
  const [x0, y0, x1, y1] = useMemo(() => layoutBounds(layout), [layout]);
  const center = useMemo(() => new THREE.Vector3(...toThree((x0 + x1) / 2, (y0 + y1) / 2, 0)), [x0, y0, x1, y1]);
  const size = Math.max(x1 - x0, y1 - y0, 4);
  const urls = assets?.urls || {};
  const splatUrl = layers.photoreal ? (cutHeight !== null || !layers.ceiling ? urls.splat_noceiling || urls.splat_web : urls.splat_web) : undefined;
  const pick = (e: ThreeEvent<PointerEvent>) => {
    if (!props.onPick || e.button !== 0) return;
    e.stopPropagation();
    props.onPick(fromThree(e.point));
  };
  return (
    <div className="viewer-wrap">
      <Canvas shadows="percentage" dpr={[1, 2]} gl={{ preserveDrawingBuffer: true, antialias: true }} onPointerMissed={(e) => e.button === 0 && props.onEmptyClick?.()}>
        <color key={pal.planBg} attach="background" args={[pal.planBg]} />
        <Lights size={size} />
        <ClipPlane height={cutHeight} />
        {mode === "walk" ? <Walk layout={layout} start={center} />
          : <CameraRig mode={mode} center={center} size={size} camera={props.camera} focus={props.focus} autoRotate={mode === "orbit" ? props.autoRotate : false} />}
        {layers.clean !== false && (
          <LayoutScene layout={layout} library={library} selection={props.selection} violating={props.violating} highlight={props.highlight}
            cutHeight={cutHeight} showCeiling={!!layers.ceiling && cutHeight === null && mode !== "plan"} showZones={layers.zones !== false}
            diffColors={props.diffColors}
            onObjectClick={props.onObjectClick ? (o, e) => props.onObjectClick!(o, e.nativeEvent.shiftKey || e.nativeEvent.ctrlKey || e.nativeEvent.metaKey) : undefined} />
        )}
        {props.ghost && <LayoutScene layout={props.ghost.layout} library={library} ghosted diffColors={props.ghost.colors} showZones={false} />}
        {splatUrl && <SplatLayer url={splatUrl} transform={assets?.transform as number[][] | undefined} onError={props.onError} />}
        {layers.points && urls.points && <PointLayer url={urls.points} onError={props.onError} color={pal.text2} />}
        {layers.heatmap && props.heat && <HeatLayer heat={props.heat} />}
        {layers.routes && props.routes && <RouteLines routes={props.routes} />}
        {layers.violations !== false && props.violations && <ViolationPins violations={props.violations} />}
        {layers.measurements !== false && props.measures && <MeasureLines items={props.measures} />}
        {props.onPick && (
          <mesh rotation={[-Math.PI / 2, 0, 0]} position={[center.x, 0.001, center.z]} onPointerDown={pick} visible={false}>
            <planeGeometry args={[size * 4, size * 4]} />
            <meshBasicMaterial />
          </mesh>
        )}
        {props.children}
        <Screenshot handle={shot} />
      </Canvas>
    </div>
  );
});
