import { Box, Cctv, Flame, GitCompareArrows, History, Radio } from "lucide-react";
import { useState } from "react";
import { Link, useParams } from "react-router-dom";

import { api } from "../api/client";
import type { Space } from "../api/types";
import { SpaceShell } from "../components/SpaceShell";
import { EmptyState, ErrorBox, Section, Skeleton, Tabs } from "../components/ui";
import { useCameraList } from "../cameras/hooks";
import { useAsync } from "../lib/hooks";
import { CompareView } from "../live/CompareView";
import { usePublishedLayout } from "../live/data";
import { HeatView } from "../live/HeatView";
import { LiveView } from "../live/LiveView";
import { ReplayView } from "../live/ReplayView";
import { useAuth } from "../store/auth";
import "../live/live.css";

type Tab = "live" | "replay" | "heat" | "compare";

const TABS = [
  { id: "live" as const, label: "Live", icon: <Radio /> },
  { id: "replay" as const, label: "Replay", icon: <History /> },
  { id: "heat" as const, label: "Heat & routes", icon: <Flame /> },
  { id: "compare" as const, label: "Compare periods", icon: <GitCompareArrows /> },
];

function LiveSkeleton() {
  return (
    <div className="split-main live-split" aria-busy="true">
      <div className="live-plan skeleton" style={{ borderRadius: 22 }} />
      <div className="stack">
        <Skeleton height={120} radius={16} />
        <Skeleton height={120} radius={16} />
        <Skeleton height={180} radius={16} />
      </div>
    </div>
  );
}

/** Live & replay: people moving on the twin right now, recorded movement, heat and routes, and period comparisons. */
export default function LivePage() {
  const { spaceId } = useParams();
  const can = useAuth((s) => s.can);
  const canManage = can("camera:manage");
  const space = useAsync(() => api.get<Space>(`/spaces/${spaceId}`), [spaceId]);
  const layout = usePublishedLayout(spaceId);
  const cameras = useCameraList(spaceId); // refreshed every few seconds while a camera streams
  const [tab, setTab] = useState<Tab>("live");

  if (space.error) return <div className="page"><ErrorBox error={space.error} retry={space.reload} /></div>;
  const id = spaceId!;
  return (
    <SpaceShell space={space.data} active="live">
      <div className="live-tabs">
        <Tabs value={tab} onChange={setTab} tabs={TABS} />
      </div>
      {(layout.loading && !layout.data) || cameras.loading ? <LiveSkeleton /> : layout.error ? <ErrorBox error={layout.error} retry={layout.reload} /> : !layout.data ? (
        <Section>
          <EmptyState art="twin" title="Publish a twin to go live"
            actions={<>
              <Link className="btn primary" to={`/spaces/${id}`}><Box />Open the overview</Link>
              {canManage && <Link className="btn" to={`/spaces/${id}/cameras`}><Cctv />Set up cameras</Link>}
            </>}>
            People are placed on the published plan of this space. Publish its scanned or drawn twin first — cameras can be
            connected in the meantime.
          </EmptyState>
        </Section>
      ) : (
        <>
          {tab === "live" && <LiveView spaceId={id} layout={layout.data} cameras={cameras.error && !cameras.data ? undefined : cameras.data} canManage={canManage} />}
          {tab === "replay" && <ReplayView spaceId={id} layout={layout.data} />}
          {tab === "heat" && <HeatView spaceId={id} layout={layout.data} />}
          {tab === "compare" && <CompareView spaceId={id} layout={layout.data} />}
        </>
      )}
    </SpaceShell>
  );
}
