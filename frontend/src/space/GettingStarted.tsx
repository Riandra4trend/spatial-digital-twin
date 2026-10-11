import { Cctv, LayoutPanelTop, ScanLine, Sparkles, X } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";

import { IconButton } from "../components/ui";

const KEY = "sdt.spaces.gettingStarted";

/** Whether the getting-started strip was dismissed in this browser. */
export function useGettingStarted(): [boolean, () => void] {
  const [hidden, setHidden] = useState(() => {
    try {
      return localStorage.getItem(KEY) === "dismissed";
    } catch {
      return false;
    }
  });
  const dismiss = () => {
    setHidden(true);
    try {
      localStorage.setItem(KEY, "dismissed");
    } catch { /* private mode: hidden for this visit only */ }
  };
  return [hidden, dismiss];
}

const STEPS = [
  { icon: ScanLine, title: "Capture", text: "Photos, a video or your phone — or a real sample to see it work first." },
  { icon: LayoutPanelTop, title: "Plan options", text: "Draw, auto-generate and compare layouts on the true-to-scale twin." },
  { icon: Cctv, title: "Go live with cameras", text: "Connect CCTV or a phone and watch people move through the twin." },
];

/** Three playful step cards (Capture · Plan options · Go live) for new organisations, dismissible. */
export function GettingStarted({ onDismiss, onNewSpace }: { onDismiss: () => void; onNewSpace?: () => void }) {
  return (
    <section className="card hero getting-started" aria-labelledby="gs-title">
      <div className="gs-head">
        <div>
          <h2 id="gs-title">Getting started</h2>
          <p className="section-sub">From an empty room to a living twin in three steps.</p>
        </div>
        <div className="gs-actions">
          <Link className="btn holo" to="/samples"><Sparkles />Try real samples</Link>
          {onNewSpace && <button type="button" className="btn" onClick={onNewSpace}>New space</button>}
          <IconButton icon={<X />} label="Hide getting started" variant="ghost" onClick={onDismiss} />
        </div>
      </div>
      <ol className="gs-steps stagger">
        {STEPS.map((s, i) => {
          const Icon = s.icon;
          return (
            <li key={s.title} className="gs-step" style={{ ["--i" as string]: i }}>
              <span className="gs-num" aria-hidden="true">{i + 1}</span>
              <span className="gs-icon" aria-hidden="true"><Icon /></span>
              <b>{s.title}</b>
              <span className="muted">{s.text}</span>
            </li>
          );
        })}
      </ol>
    </section>
  );
}
