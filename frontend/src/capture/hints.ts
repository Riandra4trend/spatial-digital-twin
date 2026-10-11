import type { CaptureHints } from "../api/types";

export interface HintInput {
  /** camera height in metres, as typed ("" = unknown) */
  height: string;
  /** horizontal field of view in degrees, as typed ("" = unknown) */
  fov: string;
}

export const EMPTY_HINTS: HintInput = { height: "", fov: "" };

const num = (s: string) => Number(s.trim().replace(",", "."));

/** Turns the optional "camera details" fields into API capture hints, with a message per invalid field. */
export function parseHints(input: HintInput, source: NonNullable<CaptureHints["source"]>): { hints: CaptureHints; errors: Partial<Record<keyof HintInput, string>> } {
  const hints: CaptureHints = { source };
  const errors: Partial<Record<keyof HintInput, string>> = {};
  if (input.height.trim()) {
    const v = num(input.height);
    if (!Number.isFinite(v) || v < 0.3 || v > 3) errors.height = "Enter a height between 0.3 and 3 m";
    else hints.camera_height_m = Math.round(v * 100) / 100;
  }
  if (input.fov.trim()) {
    const v = num(input.fov);
    if (!Number.isFinite(v) || v < 30 || v > 120) errors.fov = "Enter an angle between 30° and 120°";
    else hints.hfov_deg = Math.round(v * 10) / 10;
  }
  return { hints, errors };
}
