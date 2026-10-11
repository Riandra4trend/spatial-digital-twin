import { isHeic, MAX_PHOTOS, photoExt } from "../api/client";

/** The API rejects photos below this size on the short side and above this many pixels (services/uploads.py). */
export const PHOTO_MIN_SIDE = 480;
export const PHOTO_MAX_PIXELS = 60_000_000;
/** Accepted by pickers and drag and drop. `image/*` lets iPhones hand over HEIC photos converted to JPEG. */
export const PHOTO_ACCEPT = "image/*,.jpg,.jpeg,.png,.webp,.heic,.heif";

/** Same file picked twice (name, size and modification time). */
export const fileKey = (f: File) => `${f.name}:${f.size}:${f.lastModified}`;

export interface PhotoSorting {
  /** usable photos, in the order given, without duplicates */
  accepted: File[];
  /** HEIC/HEIF photos: must be exported as JPEG first */
  heic: File[];
  /** anything else that is not a JPEG, PNG or WebP image (or is empty) */
  unsupported: File[];
  /** files already in the set (or picked twice) */
  duplicates: number;
  /** usable photos left out because the set would exceed MAX_PHOTOS */
  overLimit: number;
}

/** Sorts newly picked files into usable photos and the ones to explain, keeping room for `existing` photos. */
export function sortPhotos(files: File[], existing: Iterable<string> = [], already = 0): PhotoSorting {
  const seen = new Set(existing);
  const out: PhotoSorting = { accepted: [], heic: [], unsupported: [], duplicates: 0, overLimit: 0 };
  for (const f of files) {
    if (isHeic(f)) {
      out.heic.push(f);
      continue;
    }
    if (!photoExt(f) || f.size === 0) {
      out.unsupported.push(f);
      continue;
    }
    const key = fileKey(f);
    if (seen.has(key)) {
      out.duplicates += 1;
      continue;
    }
    seen.add(key);
    if (already + out.accepted.length >= MAX_PHOTOS) {
      out.overLimit += 1;
      continue;
    }
    out.accepted.push(f);
  }
  return out;
}

/** One friendly sentence about what was left out of a pick (null when everything was added). */
export function sortingMessage(s: PhotoSorting): string | null {
  const parts: string[] = [];
  if (s.heic.length) parts.push(`${s.heic.length === 1 ? "1 HEIC photo" : `${s.heic.length} HEIC photos`} skipped — export them as JPEG first`);
  if (s.unsupported.length) parts.push(`${s.unsupported.length === 1 ? "1 file isn't" : `${s.unsupported.length} files aren't`} a JPEG, PNG or WebP photo`);
  if (s.duplicates) parts.push(`${s.duplicates === 1 ? "1 photo was" : `${s.duplicates} photos were`} already in the set`);
  if (s.overLimit) parts.push(`${s.overLimit} left out — a set holds at most ${MAX_PHOTOS} photos`);
  if (!parts.length) return null;
  const text = parts.join("; ");
  return text[0].toUpperCase() + text.slice(1) + ".";
}

/** Why the API would refuse a photo of this size, or null. */
export function photoSizeProblem(width: number, height: number): string | null {
  if (!(width > 0 && height > 0)) return null;
  if (Math.min(width, height) < PHOTO_MIN_SIDE) return `Too small (${width}×${height}); photos need ${PHOTO_MIN_SIDE} px on the short side`;
  if (width * height > PHOTO_MAX_PIXELS) return `Too large (${Math.round((width * height) / 1e6)} MP); the limit is ${PHOTO_MAX_PIXELS / 1e6} MP`;
  return null;
}

export type AdviceTone = "ok" | "warn" | "err" | "holo";

/** Coaching for the size of a photo set: what the pipeline can do with this many photos. */
export function photoAdvice(count: number): { tone: AdviceTone; title: string; text: string } | null {
  if (count <= 0) return null;
  if (count > MAX_PHOTOS) return { tone: "err", title: "Too many photos", text: `A photo set holds at most ${MAX_PHOTOS} photos. Remove some to continue.` };
  if (count <= 2) {
    return {
      tone: "warn", title: "A quick single-view estimate",
      text: "With one or two photos we estimate depth from each picture. For a real 3D twin add 20–60 overlapping photos.",
    };
  }
  if (count < 8) return { tone: "warn", title: "Add a few more", text: "3D needs overlap: take a photo every step or two, until you have 20 or more." };
  if (count < 20) return { tone: "holo", title: "Good start", text: "This can work. 20–60 overlapping photos usually give the best result." };
  if (count <= 60) return { tone: "ok", title: "Great amount", text: "Plenty of overlap for a solid reconstruction." };
  return { tone: "ok", title: "Lots of photos", text: "More photos take longer to process; 60–120 is usually enough for one room." };
}
