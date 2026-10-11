import { useEffect, useState } from "react";

import { wsUrl } from "../api/client";
import type { LiveSnapshot } from "../api/types";

export type LiveConnection = "connecting" | "open" | "closed" | "denied";

/**
 * The space's live feed (`/live/{space}/ws`, about 4 snapshots a second). Reconnects with back-off (1 s … 15 s);
 * stops for good when the server refuses access (close code 4403).
 */
export function useLiveSocket(spaceId: string | undefined): { snap: LiveSnapshot | null; conn: LiveConnection } {
  const [snap, setSnap] = useState<LiveSnapshot | null>(null);
  const [conn, setConn] = useState<LiveConnection>("connecting");
  useEffect(() => {
    if (!spaceId) return;
    let ws: WebSocket | null = null;
    let retry: ReturnType<typeof setTimeout> | undefined;
    let closed = false;
    let attempt = 0;
    const connect = () => {
      setConn("connecting");
      ws = new WebSocket(wsUrl(`/live/${spaceId}/ws`));
      ws.onopen = () => {
        attempt = 0;
        setConn("open");
      };
      ws.onmessage = (e) => {
        try {
          const msg = JSON.parse(e.data);
          if (msg && msg.type === "live" && Array.isArray(msg.avatars)) setSnap(msg as LiveSnapshot);
        } catch {
          /* ignore a malformed frame */
        }
      };
      ws.onclose = (e) => {
        if (closed) return;
        if (e.code === 4403) {
          setConn("denied");
          return;
        }
        setConn("closed");
        attempt += 1;
        retry = setTimeout(connect, Math.min(15000, 1000 * 2 ** attempt));
      };
    };
    // first connect on the next tick: React's development double-mount cancels it before a socket exists
    retry = setTimeout(connect, 0);
    return () => {
      closed = true;
      clearTimeout(retry);
      ws?.close();
    };
  }, [spaceId]);
  return { snap, conn };
}
