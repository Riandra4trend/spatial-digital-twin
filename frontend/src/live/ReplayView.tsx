import { History, Pause, Play, RotateCcw, Users } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { api } from "../api/client";
import type { Avatar, Layout } from "../api/types";
import { Chip, ErrorBox, IconButton, Segmented, VizCard } from "../components/ui";
import { fmtTime } from "../lib/format";
import { useLibraryIndex } from "../lib/hooks";
import { PlanCanvas } from "../plan/PlanCanvas";
import { lastPeriod, PeriodPicker, periodQuery, validPeriod, type Period } from "./PeriodPicker";

interface ReplayData { start: number; end: number; step_s: number; frames: { t: number; a: [number, number, number, number][] }[]; truncated: boolean }

const SPEEDS = ["1", "5", "10", "30", "60"] as const;
type Speed = (typeof SPEEDS)[number];

/** Recorded movement played back on the plan (1–60× speed, positions interpolated between samples). */
export function ReplayView({ spaceId, layout }: { spaceId: string; layout: Layout }) {
  const lib = useLibraryIndex();
  const [period, setPeriod] = useState<Period>(() => lastPeriod(3600_000));
  const [data, setData] = useState<ReplayData | null>(null);
  const [t, setT] = useState(0);
  const [speed, setSpeed] = useState<Speed>("10");
  const [playing, setPlaying] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const raf = useRef(0);

  const load = useCallback(async (p: Period) => {
    if (!validPeriod(p)) {
      setError(new Error("The end of the period must be after its start."));
      return;
    }
    setBusy(true);
    setError(null);
    setPlaying(false);
    try {
      const span = (new Date(p[1]).getTime() - new Date(p[0]).getTime()) / 1000;
      const step = span > 6 * 3600 ? 10 : span > 3600 ? 3 : 1;
      const d = await api.get<ReplayData>(`/spaces/${spaceId}/replay`, { ...periodQuery(p), step });
      setData(d);
      setT(d.frames[0]?.t ?? d.start);
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  }, [spaceId]);

  useEffect(() => {
    load(lastPeriod(3600_000));
  }, [load]);

  useEffect(() => {
    if (!playing || !data) return;
    let last = performance.now();
    const tick = (ts: number) => {
      const dt = (ts - last) / 1000;
      last = ts;
      setT((v) => {
        const nv = v + dt * Number(speed);
        if (nv >= data.end) {
          setPlaying(false);
          return data.end;
        }
        return nv;
      });
      raf.current = requestAnimationFrame(tick);
    };
    raf.current = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf.current);
  }, [playing, speed, data]);

  const avatars: Avatar[] = useMemo(() => {
    if (!data || !data.frames.length) return [];
    let i = data.frames.findIndex((f) => f.t > t);
    if (i === -1) i = data.frames.length;
    const a = data.frames[Math.max(0, i - 1)], b = data.frames[Math.min(i, data.frames.length - 1)];
    const k = b.t > a.t ? Math.min(1, Math.max(0, (t - a.t) / (b.t - a.t))) : 0;
    const nextById = new Map(b.a.map((p) => [p[0], p]));
    return a.a.map(([id, x, y, role]) => {
      const n = nextById.get(id);
      const px = n ? x + (n[1] - x) * k : x, py = n ? y + (n[2] - y) * k : y;
      return { id: String(id), x: px, y: py, vx: 0, vy: 0, role: role === 1 ? "employee" : role === 0 ? "customer" : "unknown", cameras: 1, level: "L0" } as Avatar;
    });
  }, [data, t]);

  const empty = data !== null && data.frames.length === 0;
  const atEnd = data !== null && t >= data.end;
  return (
    <div className="stack">
      <div className="card live-controls">
        <PeriodPicker value={period} onChange={setPeriod} onPreset={load} />
        <button type="button" className="btn primary" disabled={busy} onClick={() => load(period)}>
          {busy ? <span className="spin" /> : <History />}Load replay
        </button>
      </div>
      <ErrorBox error={error} retry={() => load(period)} />
      <VizCard className="live-plan replay-plan" hud={{
        tl: data && !empty ? <>
          <span className="badge mono">{fmtTime(t * 1000)}</span>
          <Chip tone="sunset" icon={<Users />}>{avatars.length} {avatars.length === 1 ? "person" : "people"}</Chip>
        </> : undefined,
      }}>
        <PlanCanvas layout={layout} library={lib.data} avatars={avatars} avatarTrail={1.5} />
        {empty && (
          <div className="viz-note"><History />No recorded movement in this period. Try a longer range.</div>
        )}
      </VizCard>
      {data && !empty && (
        <div className="card replay-bar">
          <IconButton variant="primary" icon={playing ? <Pause /> : atEnd ? <RotateCcw /> : <Play />} label={playing ? "Pause" : atEnd ? "Play again" : "Play"}
            onClick={() => {
              if (atEnd) setT(data.frames[0]?.t ?? data.start);
              setPlaying(!playing);
            }} />
          <input className="grow replay-range" type="range" min={data.start} max={data.end} step={1} value={t}
            onChange={(e) => setT(Number(e.target.value))} aria-label="Replay time" />
          <Segmented label="Playback speed" value={speed} onChange={setSpeed} options={SPEEDS.map((s) => ({ id: s, label: `${s}×` }))} />
          {data.truncated && <span className="small muted">Long period: only the first part is shown.</span>}
        </div>
      )}
    </div>
  );
}
