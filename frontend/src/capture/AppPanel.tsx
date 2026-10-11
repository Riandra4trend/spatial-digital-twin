import { Download, Footprints, ScanQrCode, Smartphone, TriangleAlert, Wifi } from "lucide-react";
import { useEffect, useState } from "react";

import { api, API_BASE } from "../api/client";
import type { Space } from "../api/types";
import { CopyField, QrCode, Segmented } from "../components/ui";

interface Lan { hosts: string[]; api_port: number | null; https_hint?: string }

const isLocalHost = (h: string) => h === "localhost" || h === "[::1]" || h === "::1" || /^127\./.test(h);

/** The API address a phone can use: this page's origin, or (on localhost) the same port on a LAN address. */
export function phoneApiBase(loc: { protocol: string; hostname: string; port: string; origin: string }, lanHost: string | null): string {
  if (!isLocalHost(loc.hostname) || !lanHost) return `${loc.origin}${API_BASE}`;
  return `${loc.protocol}//${lanHost}${loc.port ? `:${loc.port}` : ""}${API_BASE}`;
}

/** "Phone app": a QR code with the server address for the capture app, plus the steps. */
export function AppPanel({ space }: { space: Space }) {
  const [lan, setLan] = useState<Lan | null>(null);
  const [host, setHost] = useState<string | null>(null);
  const local = isLocalHost(window.location.hostname);
  useEffect(() => {
    if (!local) return;
    let alive = true;
    api.get<Lan>("/system/lan").then((r) => alive && setLan(r)).catch(() => undefined);
    return () => {
      alive = false;
    };
  }, [local]);
  const hosts = lan?.hosts ?? [];
  const chosen = host ?? hosts[0] ?? null;
  const base = phoneApiBase(window.location, local ? chosen : null);
  return (
    <div className="app-panel">
      <div className="app-qr">
        <QrCode value={base} size={208} label="QR code with the server address for the capture app" />
        {local && hosts.length > 1 && (
          <Segmented label="Network address" value={chosen ?? ""} onChange={setHost} options={hosts.map((h) => ({ id: h, label: h }))} />
        )}
        <CopyField label="Server address" value={base} />
      </div>
      <div className="stack">
        <ol className="app-steps">
          <li><span className="app-step-icon" aria-hidden="true"><Download /></span><span><b>Install the capture app</b><span className="muted">An iPhone or iPad Pro with LiDAR gives true-to-scale depth; ARCore Android phones work too.</span></span></li>
          <li><span className="app-step-icon" aria-hidden="true"><ScanQrCode /></span><span><b>Scan this code in the app</b><span className="muted">It fills in the server address. Keep the phone on the same Wi-Fi as this computer.</span></span></li>
          <li><span className="app-step-icon" aria-hidden="true"><Footprints /></span><span><b>Pick “{space.name}” and walk slowly</b><span className="muted">2–5 minutes along the walls. The app records camera poses and depth as you go.</span></span></li>
          <li><span className="app-step-icon" aria-hidden="true"><Smartphone /></span><span><b>It uploads by itself</b><span className="muted">The capture shows up under Recent captures, with every step in the Pipeline Lab.</span></span></li>
        </ol>
        {local && (
          <div className="warn-box row">
            <TriangleAlert className="box-icon" aria-hidden="true" />
            <span>
              {chosen
                ? <>A phone can't open <span className="mono">localhost</span>, so the code uses this computer's network address <span className="mono">{chosen}</span>.</>
                : <>A phone can't open <span className="mono">localhost</span>. Open this page with your computer's network address (for example <span className="mono">http://192.168.1.20:{window.location.port || "80"}</span>) and scan again.</>}
            </span>
          </div>
        )}
        <details className="cap-advanced">
          <summary><Wifi aria-hidden="true" />Not connecting?</summary>
          <p className="small muted">
            The server must accept connections from your network, and the phone must be on the same Wi-Fi. For development, start the
            web app with <span className="mono">npm run dev:lan</span>, which serves it on your network over https.
          </p>
          <CopyField label="Space ID (if the app asks for it)" value={space.id} />
        </details>
      </div>
    </div>
  );
}
