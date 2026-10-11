// Data helpers shared by the Live and Cameras pages.
import { useEffect, useState } from "react";

import { api } from "../api/client";
import type { Layout, Option, Twin } from "../api/types";
import { useAsync } from "../lib/hooks";

/**
 * The layout people are tracked on: the baseline option of the space's published twin (as the live hub uses).
 * `data` is null when the space has no published twin yet.
 */
export function usePublishedLayout(spaceId: string | undefined) {
  return useAsync<Layout | null>(async () => {
    if (!spaceId) return null;
    const twins = await api.get<Twin[]>(`/spaces/${spaceId}/twins`);
    const twin = twins.find((t) => t.status === "published");
    if (!twin) return null;
    const options = await api.get<Option[]>(`/twins/${twin.id}/options`);
    const base = options.find((o) => o.is_baseline) || options[0];
    return base ? (await api.get<Option & { layout: Layout }>(`/options/${base.id}`)).layout : twin.layout;
  }, [spaceId]);
}

/** False while the browser tab is hidden (pause polling and live previews). */
export function useDocumentVisible(): boolean {
  const [visible, setVisible] = useState(() => typeof document === "undefined" || document.visibilityState !== "hidden");
  useEffect(() => {
    const on = () => setVisible(document.visibilityState !== "hidden");
    document.addEventListener("visibilitychange", on);
    return () => document.removeEventListener("visibilitychange", on);
  }, []);
  return visible;
}

/** `<input type="datetime-local">` value for a date, in local time. */
export const isoLocal = (d: Date) => new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
