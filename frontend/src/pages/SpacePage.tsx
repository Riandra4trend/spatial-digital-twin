import { Ellipsis, Images, Pencil, Plus, ScanLine, Trash2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import { api } from "../api/client";
import type { Option, Scan, Space, SpaceSummary, Twin } from "../api/types";
import { prefersReducedMotion } from "../components/celebrate";
import { SpaceShell } from "../components/SpaceShell";
import { Confirm, ErrorBox, Popover, Section, Skeleton } from "../components/ui";
import { useAsync, usePoll } from "../lib/hooks";
import { CaptureList } from "../space/CaptureList";
import { isActiveScan } from "../space/captures";
import { FloorPlansSection } from "../space/FloorPlansSection";
import { Journey } from "../space/Journey";
import { OptionsSection } from "../space/OptionsSection";
import { baselineOption, pickTwin, reviewTwin } from "../space/overview";
import { ShareSection } from "../space/ShareSection";
import { SpaceForm } from "../space/SpaceForm";
import { SpaceLoadError } from "../space/SpaceLoadError";
import { StartSection } from "../space/StartSection";
import { TwinHero } from "../space/TwinHero";
import { useAuth } from "../store/auth";
import { toast } from "../store/toast";
import "../space/space.css";

/** Scrolls to a section and moves keyboard focus into it. */
function goTo(id: string) {
  const el = document.getElementById(id);
  if (!el) return;
  el.scrollIntoView({ behavior: prefersReducedMotion() ? "auto" : "smooth", block: "start" });
  el.querySelector<HTMLElement>("button:not([disabled]), a[href], input, select")?.focus({ preventScroll: true });
}

function SpaceMenu({ onEdit, onDelete }: { onEdit?: () => void; onDelete?: () => void }) {
  if (!onEdit && !onDelete) return null;
  return (
    <Popover role="menu" align="end" label="Space actions" trigger={<button type="button" className="btn icon space-menu-btn" aria-label="Space actions"><Ellipsis /></button>}>
      {(close) => (
        <div className="menu">
          {onEdit && <button type="button" className="menu-item" onClick={() => { close(); onEdit(); }}><Pencil />Edit details</button>}
          {onDelete && <button type="button" className="menu-item danger" onClick={() => { close(); onDelete(); }}><Trash2 />Delete space…</button>}
        </div>
      )}
    </Popover>
  );
}

/**
 * Space overview (inside SpaceShell): the twin in 3D with quick actions and the space journey, layout options,
 * recent captures with their Lab verdicts, floor plans and sharing. Without a twin it starts with capture.
 */
export default function SpacePage() {
  const { spaceId = "" } = useParams();
  const nav = useNavigate();
  const can = useAuth((s) => s.can);
  const space = useAsync(() => api.get<Space>(`/spaces/${spaceId}`), [spaceId]);
  const twins = useAsync(() => api.get<Twin[]>(`/spaces/${spaceId}/twins`), [spaceId]);
  const scans = useAsync(() => api.get<Scan[]>(`/spaces/${spaceId}/scans`), [spaceId]);
  const summary = useAsync(() => api.get<SpaceSummary>(`/spaces/${spaceId}/summary`), [spaceId]);
  const twin = pickTwin(twins.data);
  const review = reviewTwin(twins.data);
  const options = useAsync(() => (twin ? api.get<Option[]>(`/twins/${twin.id}/options`) : Promise.resolve([] as Option[])), [twin?.id]);
  const [editing, setEditing] = useState(false);
  const [deleting, setDeleting] = useState(false);

  // While captures process, poll them; when the last one finishes, refresh the twins (a new twin may be waiting).
  const active = (scans.data || []).some(isActiveScan);
  usePoll(() => scans.reload(), 3000, active);
  const wasActive = useRef(false);
  const { reload: reloadTwins } = twins;
  const { reload: reloadSummary } = summary;
  useEffect(() => {
    if (wasActive.current && !active) {
      reloadTwins();
      reloadSummary();
    }
    wasActive.current = active;
  }, [active, reloadTwins, reloadSummary]);

  if (space.error) return <SpaceLoadError error={space.error} retry={space.reload} />;
  const s = space.data;
  const loadingTwins = twins.loading && !twins.data;
  const editorOption = baselineOption(options.data);
  const shareable = !!twin && can("share:create");
  return (
    <SpaceShell space={s} active="overview" actions={
      <SpaceMenu onEdit={can("space:edit") ? () => setEditing(true) : undefined} onDelete={can("space:delete") ? () => setDeleting(true) : undefined} />
    }>
      <ErrorBox error={twins.error} retry={twins.reload} />
      {loadingTwins || !s ? (
        <div className="split-main overview-top">
          <Skeleton height={420} radius={22} />
          <Skeleton height={420} radius={16} />
        </div>
      ) : twin ? (
        <div className="split-main overview-top">
          <TwinHero twin={twin} seed={s.id} editorOption={editorOption} review={review} onShare={shareable ? () => goTo("share") : undefined} />
          <Journey spaceId={s.id} summary={summary.data} hasTwin onPlan={() => goTo("options")} />
        </div>
      ) : (
        <StartSection space={s} activeScan={(scans.data || []).find(isActiveScan) ?? null} onCreated={() => {
          twins.reload();
          summary.reload();
        }} />
      )}

      {s && twin && twin.status !== "review" && <OptionsSection space={s} twin={twin} options={options} />}

      {s && (
        <Section id="captures" title="Recent captures" subtitle="Each capture's processing steps, real intermediate images and verdict live in its Pipeline Lab."
          actions={can("scan:upload") && (scans.data?.length ?? 0) > 0 ? <Link className="btn" to={`/spaces/${s.id}/capture`}><Plus />New capture</Link> : undefined}>
          <ErrorBox error={scans.error} retry={scans.reload} />
          {scans.loading && !scans.data ? (
            <div className="stack" style={{ gap: 10 }}><Skeleton height={76} radius={16} /><Skeleton height={76} radius={16} /></div>
          ) : (scans.data?.length ?? 0) === 0 ? (
            <div className="inline-empty">
              <span className="inline-empty-icon" aria-hidden="true"><Images /></span>
              <span className="inline-empty-text">
                <b>No captures yet</b>
                <span>Photos, a walkthrough video or the phone app — every capture gets its own Pipeline Lab.</span>
              </span>
              {can("scan:upload") && <Link className="btn" to={`/spaces/${s.id}/capture`}><ScanLine />Capture this space</Link>}
            </div>
          ) : (
            <CaptureList scans={scans.data!} onChanged={() => {
              scans.reload();
              summary.reload();
            }} limit={5} />
          )}
        </Section>
      )}

      {s && (
        <div className="overview-secondary">
          <FloorPlansSection space={s} onApplied={() => {
            twins.reload();
            summary.reload();
          }} />
          {shareable && twin && <ShareSection space={s} twin={twin} options={options.data || []} />}
        </div>
      )}

      {editing && s && <SpaceForm space={s} onClose={() => setEditing(false)} onSaved={(n) => space.setData(n)} />}
      {deleting && s && (
        <Confirm title="Delete space" danger confirmLabel="Delete space and data" onClose={() => setDeleting(false)}
          text={<p>This removes “{s.name}”, its twins and options, and permanently deletes every capture file. This cannot be undone.</p>}
          onConfirm={async () => {
            await api.del(`/spaces/${s.id}`);
            toast.success("Space deleted");
            nav("/");
          }} />
      )}
    </SpaceShell>
  );
}
