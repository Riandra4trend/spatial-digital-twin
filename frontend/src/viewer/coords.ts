// Plan (x, y, z-up, metres) ↔ three.js (y-up). A proper rotation: three = (x, z, -y); rotation.y = plan rotation.
import * as THREE from "three";

import type { Vec2 } from "../api/types";

export const toThree = (x: number, y: number, z = 0): [number, number, number] => [x, z, -y];
export const fromThree = (v: THREE.Vector3): [number, number, number] => [v.x, -v.z, v.y];
export const toThreeV = (x: number, y: number, z = 0) => new THREE.Vector3(x, z, -y);

/** Group rotation mapping plan-frame assets (point clouds, splats) into the three.js frame. */
export const PLAN_TO_THREE_ROTATION: [number, number, number] = [-Math.PI / 2, 0, 0];

/** THREE.Shape in the x/-y plane for a plan polygon (use with rotation-x = -π/2 to lie on the floor). */
export function planShape(poly: Vec2[]): THREE.Shape {
  const s = new THREE.Shape();
  poly.forEach(([x, y], i) => (i === 0 ? s.moveTo(x, y) : s.lineTo(x, y)));
  s.closePath();
  return s;
}
