import {
  Activity,
  Camera,
  Cctv,
  Download,
  Gauge,
  Layers,
  PartyPopper,
  Plus,
  Radio,
  Settings2,
  Sparkles,
  Trash2,
  Users,
  Wand2,
} from "lucide-react";
import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";

import { Orbi, type OrbiMood } from "../components/brand";
import { celebrate } from "../components/celebrate";
import {
  Chip,
  Confirm,
  CopyField,
  Dropzone,
  EmptyState,
  ErrorBox,
  Field,
  IconButton,
  Modal,
  PageHeader,
  Popover,
  Progress,
  ProgressRing,
  QrCode,
  Section,
  Segmented,
  Skeleton,
  Spinner,
  StatTile,
  StatusBadge,
  Tabs,
  VizCard,
  type EmptyArtKind,
} from "../components/ui";
import { toast } from "../store/toast";
import { heatColor } from "../theme/vizPalette";

const STATUSES = ["published", "review", "failed", "queued", "running", "live", "connecting", "waiting_device", "works", "partial",
  "pending", "skipped", "not_fetched", "loaded", "uncalibrated", "offline"];
const MOODS: OrbiMood[] = ["idle", "thinking", "happy", "sad", "wave", "curious"];
const ARTS: EmptyArtKind[] = ["orbi", "camera", "photos", "twin", "chart", "live", "lab"];

/**
 * Development-only gallery of the design system (route /dev/ui, absent from production builds). Query flags open
 * overlays for screenshots: ?modal=1, ?confirm=1, ?toasts=1.
 */
export default function UiGalleryPage() {
  const [params] = useSearchParams();
  const [tab, setTab] = useState<"live" | "replay" | "heat" | "compare">("live");
  const [seg, setSeg] = useState<"2d" | "split" | "3d">("split");
  const [modal, setModal] = useState(params.get("modal") === "1");
  const [confirm, setConfirm] = useState(params.get("confirm") === "1");
  const [files, setFiles] = useState<File[]>([]);
  const toasted = params.get("toasts") === "1";
  useEffect(() => {
    if (!toasted) return;
    const t = setTimeout(() => {
      toast.success("Your twin is ready! ✨");
      toast.info("Upload complete — processing started");
      toast.error(new Error("Cannot reach the camera. Is it on the same network?"));
    }, 50);
    return () => clearTimeout(t);
  }, [toasted]);
  return (
    <div className="page">
      <PageHeader title="Design system" subtitle="Warm Holo components, as page agents use them." icon={<Sparkles />}
        crumbs={[{ label: "Spaces", to: "/" }, { label: "Design system" }]}
        actions={<>
          <button className="btn" onClick={() => toast.info("Saved as a draft")}><Download />Export</button>
          <button className="btn primary" onClick={(e) => { const r = e.currentTarget.getBoundingClientRect(); celebrate({ x: r.left + r.width / 2, y: r.top }); toast.success("Your twin is ready! ✨"); }}><PartyPopper />Celebrate</button>
        </>} />

      <Section title="Buttons" subtitle="One primary action per view; holo for AI, 3D and live features.">
        <div className="cluster">
          <button className="btn primary">Primary</button>
          <button className="btn holo"><Wand2 />Holo</button>
          <button className="btn">Default</button>
          <button className="btn ghost">Ghost</button>
          <button className="btn danger"><Trash2 />Danger</button>
          <button className="btn primary danger">Delete forever</button>
          <button className="btn active">Active</button>
          <button className="btn" disabled>Disabled</button>
          <button className="btn primary"><span className="spin" />Saving</button>
        </div>
        <div className="cluster">
          <button className="btn primary lg"><Plus />Large primary</button>
          <button className="btn lg">Large</button>
          <button className="btn sm">Small</button>
          <button className="btn sm primary">Small primary</button>
          <IconButton icon={<Settings2 />} label="Settings" />
          <IconButton icon={<Layers />} label="Layers" variant="ghost" />
          <IconButton icon={<Camera />} label="Camera" variant="holo" />
          <IconButton icon={<Plus />} label="Add" variant="primary" size="lg" />
          <IconButton icon={<Trash2 />} label="Remove" variant="danger" size="sm" />
        </div>
      </Section>

      <Section title="Badges, chips and status" solid>
        <div className="cluster">{STATUSES.map((s) => <StatusBadge key={s} status={s} />)}</div>
        <div className="cluster">
          <Chip>Neutral</Chip>
          <Chip tone="ok" icon={<Radio />}>3 cameras live</Chip>
          <Chip tone="warn">Needs calibration</Chip>
          <Chip tone="err">Offline</Chip>
          <Chip tone="holo" icon={<Sparkles />}>AI</Chip>
          <Chip tone="sunset" icon={<Users />}>12 people</Chip>
          <span className="badge live">Live</span>
          <span className="mono small">fps 5.8 · 240 ms</span>
          <kbd>Ctrl</kbd><kbd>S</kbd>
        </div>
      </Section>

      <div className="grid-auto">
        <StatTile label="People inside" value={12} unit="people" hint="9 customers · 3 staff" icon={<Users />} tone="sunset" />
        <StatTile label="Tables occupied" value="7/10" hint="70 %" icon={<Gauge />} tone="holo" />
        <StatTile label="Longest queue" value={4} unit="min" hint="Counter" icon={<Activity />} tone="warn" />
        <StatTile label="Scan quality" value={86} unit="/100" hint="Great fit · 8 cm" tone="ok" />
      </div>

      <div className="split-main">
        <VizCard height={320} hud={{
          tl: <><span className="badge live">Live</span><span className="badge">latency 0.4 s</span></>,
          tr: <Chip tone="sunset" icon={<Users />}>3 people</Chip>,
          bl: <span className="badge"><Cctv />Front door · <span className="mono">5.8 fps</span></span>,
          br: <IconButton icon={<Layers />} label="Layers" size="sm" />,
        }}>
          <svg viewBox="0 0 400 240" style={{ width: "100%", height: "100%" }} preserveAspectRatio="xMidYMid slice">
            <rect width="400" height="240" fill="var(--plan-bg)" />
            {Array.from({ length: 21 }, (_, i) => <line key={`v${i}`} x1={i * 20} y1={0} x2={i * 20} y2={240} stroke="var(--plan-grid)" />)}
            {Array.from({ length: 13 }, (_, i) => <line key={`h${i}`} x1={0} y1={i * 20} x2={400} y2={i * 20} stroke="var(--plan-grid)" />)}
            {[0.2, 0.45, 0.7, 0.95].map((t, i) => <circle key={t} cx={110 + i * 60} cy={140 - i * 10} r={34} fill={heatColor(t, 0.55)} />)}
            <rect x="40" y="40" width="320" height="160" fill="none" stroke="var(--wall)" strokeWidth="5" rx="2" />
            <path d="M300 60 L360 40 L360 120 Z" fill="var(--viz-camera-fill)" stroke="var(--viz-camera)" />
            <circle cx="120" cy="150" r="7" fill="var(--viz-avatar-customer)" stroke="#fff" strokeWidth="2" />
            <circle cx="210" cy="110" r="7" fill="var(--viz-avatar-staff)" stroke="#fff" strokeWidth="2" />
            <circle cx="260" cy="160" r="7" fill="var(--viz-avatar-customer)" stroke="#fff" strokeWidth="2" />
            <rect x="150" y="70" width="40" height="28" fill="var(--viz-table-top)" stroke="var(--viz-sel)" strokeWidth="2.5" />
          </svg>
        </VizCard>
        <Section title="Side rail" subtitle="split-main collapses below 1000 px">
          <div className="legend"><span style={{ ["--c" as string]: "var(--viz-avatar-customer)" }}>customer</span><span style={{ ["--c" as string]: "var(--viz-avatar-staff)" }}>staff</span><span style={{ ["--c" as string]: "var(--viz-queue)" }}>queue line</span></div>
          <div className="viol">Door blocked by Table 4</div>
          <div className="viol warning">Aisle narrower than 0.9 m</div>
          <div className="viol info">Fire exit is 31 m away</div>
          <div className="row wrap"><div className="kpi"><span className="small muted">Capacity</span><span className="v">32</span><span className="r">28 seats + 4 standing</span></div></div>
        </Section>
      </div>

      <Section title="Feedback">
        <div className="row wrap" style={{ gap: 16 }}>
          <Tabs value={tab} onChange={setTab} tabs={[{ id: "live", label: "Live", icon: <Radio /> }, { id: "replay", label: "Replay" }, { id: "heat", label: "Heat & routes" }, { id: "compare", label: "Compare periods" }]} />
          <Tabs size="sm" value={tab} onChange={setTab} tabs={[{ id: "live", label: "Live" }, { id: "replay", label: "Replay" }, { id: "heat", label: "Heat" }, { id: "compare", label: "Compare" }]} />
          <Segmented label="View" value={seg} onChange={setSeg} options={[{ id: "2d", label: "2D" }, { id: "split", label: "Split" }, { id: "3d", label: "3D" }]} />
          <Spinner label="Checking" />
        </div>
        <div className="grid2">
          <Progress value={0.42} label="Uploading photo_0012.jpg · 21 MB of 50 MB" />
          <Progress value={0.7} label="Finding camera positions" shimmer />
        </div>
        <div className="cluster" style={{ gap: 16 }}>
          <ProgressRing value={0.66} size={56} />
          <ProgressRing value={0.3} size={44} tone="holo" />
          <ProgressRing value={1} size={44} tone="ok" />
          <ProgressRing value={null} size={36} />
          <Skeleton width={160} height={14} />
          <Skeleton width={90} height={28} radius={999} />
        </div>
        <ErrorBox error={new Error("Hmm — not enough overlap between photos. Try 20–60 photos while walking around the room.")} retry={() => toast.info("Retrying")} />
        <div className="warn-box">A scanned twin is waiting for review.</div>
        <div className="ok-box">No issues: aisles, doors, exits, wheelchair routes and capacity all pass.</div>
        <div className="info-box">Previews hidden: install the person/face models.</div>
      </Section>

      <Section title="Overlays">
        <div className="cluster">
          <button className="btn" onClick={() => setModal(true)}>Open modal</button>
          <button className="btn danger" onClick={() => setConfirm(true)}>Open confirm</button>
          <button className="btn" onClick={() => toast.info("Upload complete — processing started")}>Info toast</button>
          <button className="btn" onClick={() => toast.success("Camera is live")}>Success toast</button>
          <button className="btn" onClick={() => toast.error("Cannot reach the camera")}>Error toast</button>
          <Popover align="start" role="menu" label="Export" trigger={<button className="btn"><Download />Export</button>}>
            {(close) => (
              <div className="menu">
                <div className="menu-label">Download</div>
                <button className="menu-item" onClick={close}>glTF 3D model (.glb)</button>
                <button className="menu-item" onClick={close}>DXF plan</button>
                <button className="menu-item" onClick={close}>Dimensioned PDF plan</button>
                <div className="menu-sep" />
                <button className="menu-item danger" onClick={close}><Trash2 />Remove</button>
              </div>
            )}
          </Popover>
          <span className="small muted">{toasted ? "Toasts fired from ?toasts=1" : ""}</span>
        </div>
      </Section>

      <div className="grid2">
        <Section title="Forms">
          <Field label="Camera name" hint="Shown on tiles and in alerts"><input defaultValue="Front door" /></Field>
          <Field label="Source"><select defaultValue="rtsp"><option value="rtsp">CCTV / IP camera (RTSP, HTTP)</option><option value="file">Video file</option></select></Field>
          <Field label="Notes"><textarea placeholder="Anything the team should know" /></Field>
          <div className="cluster">
            <label className="row small"><input type="checkbox" defaultChecked />Blur faces</label>
            <label className="row small"><input type="radio" name="r" defaultChecked />Customer</label>
            <label className="row small"><input type="radio" name="r" />Staff</label>
            <input type="range" min={0} max={10} defaultValue={4} aria-label="fps" />
          </div>
          <input type="file" />
        </Section>
        <Section title="Share and upload">
          <Dropzone accept="image/*,.mp4,.mov,.webm" multiple onFiles={setFiles} />
          {files.length > 0 && <span className="small muted">{files.length} file(s) chosen</span>}
          <div className="row wrap" style={{ alignItems: "flex-start", gap: 16 }}>
            <QrCode value="https://192.168.1.20:5173/device/abc?pair=demo" size={132} />
            <div className="grow col"><CopyField label="Pairing link" value="https://192.168.1.20:5173/device/abc?pair=demo" /></div>
          </div>
        </Section>
      </div>

      <Section title="Tables" solid>
        <div className="scroll-x">
          <table className="t">
            <thead><tr><th>Name</th><th>Status</th><th className="num">Capacity</th><th className="num">Free floor</th><th /></tr></thead>
            <tbody>
              <tr><td>As-built</td><td><StatusBadge status="published" /></td><td className="num">32</td><td className="num">105.6 m²</td><td><button className="btn sm">Duplicate</button></td></tr>
              <tr className="sel"><td>Option B – booths</td><td><StatusBadge status="review" /></td><td className="num">36</td><td className="num">98.2 m²</td><td><select defaultValue="a"><option value="a">planner</option></select></td></tr>
              <tr className="click"><td>Option C – long tables</td><td><StatusBadge status="failed" /></td><td className="num">40</td><td className="num">91.0 m²</td><td /></tr>
            </tbody>
          </table>
        </div>
      </Section>

      <Section title="Orbi">
        <div className="cluster" style={{ gap: 24 }}>{MOODS.map((m) => <div key={m} className="col" style={{ alignItems: "center" }}><Orbi mood={m} size={84} /><span className="small muted">{m}</span></div>)}</div>
      </Section>

      <div className="grid-auto">
        {ARTS.map((a) => (
          <div key={a} className="card"><EmptyState art={a} title={`Empty: ${a}`} actions={<button className="btn sm">Action</button>}>Short, friendly guidance.</EmptyState></div>
        ))}
        <div className="card hero"><h2>Hero card</h2><p className="muted">Gradient border with a warm wash.</p></div>
        <a className="card interactive" href="#top" onClick={(e) => e.preventDefault()}><h2>Interactive card</h2><p className="muted">Lifts on hover.</p></a>
      </div>

      {modal && (
        <Modal title="Add camera" onClose={() => setModal(false)} footer={<><button className="btn" onClick={() => setModal(false)}>Cancel</button><button className="btn primary" onClick={() => setModal(false)}>Add camera</button></>}>
          <p className="muted">Connect CCTV, a video file, or just your phone.</p>
          <Field label="Name"><input defaultValue="Front door" /></Field>
          <Field label="Stream URL" hint="rtsp://user:password@192.168.1.10:554/Streaming/Channels/101"><input placeholder="rtsp://…" /></Field>
        </Modal>
      )}
      {confirm && <Confirm title="Remove camera" danger confirmLabel="Remove" text="Remove “Front door”? Its stream stops and its calibration is deleted." onClose={() => setConfirm(false)} onConfirm={() => setConfirm(false)} />}
    </div>
  );
}
