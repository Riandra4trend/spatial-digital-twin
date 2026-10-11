import { TriangleAlert, X } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { IconButton } from "../components/ui";
import { fileKey, photoSizeProblem, sortPhotos, type PhotoSorting } from "./photos";

export interface TrayPhoto {
  id: string;
  file: File;
  /** object URL for the thumbnail (revoked when removed) */
  url: string;
  key: string;
  width?: number;
  height?: number;
}

let seq = 0;

/** A growing set of photos with thumbnails; object URLs are released when photos are removed or the set unmounts. */
export function usePhotoSet() {
  const [photos, setPhotos] = useState<TrayPhoto[]>([]);
  const latest = useRef<TrayPhoto[]>([]);
  useEffect(() => {
    latest.current = photos;
  }, [photos]);
  useEffect(() => () => latest.current.forEach((p) => URL.revokeObjectURL(p.url)), []);

  const add = useCallback((files: File[]): PhotoSorting => {
    const current = latest.current;
    const sorting = sortPhotos(files, current.map((p) => p.key), current.length);
    if (sorting.accepted.length) {
      const fresh = sorting.accepted.map((file) => ({ id: `ph${++seq}`, file, url: URL.createObjectURL(file), key: fileKey(file) }));
      latest.current = [...current, ...fresh];
      setPhotos(latest.current);
    }
    return sorting;
  }, []);

  const remove = useCallback((ids: string[]) => {
    const drop = new Set(ids);
    for (const p of latest.current) if (drop.has(p.id)) URL.revokeObjectURL(p.url);
    latest.current = latest.current.filter((p) => !drop.has(p.id));
    setPhotos(latest.current);
  }, []);

  const clear = useCallback(() => {
    latest.current.forEach((p) => URL.revokeObjectURL(p.url));
    latest.current = [];
    setPhotos([]);
  }, []);

  const measured = useCallback((id: string, width: number, height: number) => {
    setPhotos((list) => (list.some((p) => p.id === id && (p.width !== width || p.height !== height))
      ? list.map((p) => (p.id === id ? { ...p, width, height } : p))
      : list));
  }, []);

  const problems = useMemo(() => photos.filter((p) => p.width && p.height && photoSizeProblem(p.width, p.height)), [photos]);
  return { photos, add, remove, clear, measured, problems };
}

export type PhotoSet = ReturnType<typeof usePhotoSet>;

const PAGE = 48;

/** Thumbnail grid (numbered in upload order) with remove buttons and size warnings. */
export function PhotoTray({ set, disabled }: { set: PhotoSet; disabled?: boolean }) {
  const [all, setAll] = useState(false);
  const { photos } = set;
  if (!photos.length) return null;
  const shown = all ? photos : photos.slice(0, PAGE);
  return (
    <div className="photo-tray-wrap">
      <ul className={`photo-tray${disabled ? " disabled" : ""}`} aria-label="Selected photos">
        {shown.map((p, i) => {
          const problem = p.width && p.height ? photoSizeProblem(p.width, p.height) : null;
          return (
            <li key={p.id} className={`photo-thumb${problem ? " bad" : ""}`} style={{ ["--i" as string]: Math.min(i, 24) }}>
              <img src={p.url} alt={`Photo ${i + 1}: ${p.file.name}`} loading="lazy" decoding="async"
                onLoad={(e) => set.measured(p.id, e.currentTarget.naturalWidth, e.currentTarget.naturalHeight)} />
              <span className="photo-num">{i + 1}</span>
              {problem && <span className="photo-problem" title={problem}><TriangleAlert aria-label={problem} /></span>}
              {!disabled && <IconButton icon={<X />} label={`Remove photo ${i + 1}`} size="sm" className="photo-remove" onClick={() => set.remove([p.id])} />}
            </li>
          );
        })}
        {!all && photos.length > PAGE && (
          <li className="photo-more">
            <button type="button" className="btn ghost sm" onClick={() => setAll(true)}>+{photos.length - PAGE} more</button>
          </li>
        )}
      </ul>
    </div>
  );
}
