import { LayoutGrid, Plus, Search, Sparkles, X } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";

import { api } from "../api/client";
import type { Space } from "../api/types";
import { Orbi } from "../components/brand";
import { EmptyState, ErrorBox, IconButton, PageHeader, Skeleton } from "../components/ui";
import { useAsync } from "../lib/hooks";
import { GettingStarted, useGettingStarted } from "../space/GettingStarted";
import { SpaceCard } from "../space/SpaceCard";
import { SpaceForm } from "../space/SpaceForm";
import { useAuth } from "../store/auth";
import "../space/space.css";

// Kept here for pages that import it from the Spaces page.
export { SpaceForm };

/** Home: every space as a card (seeded art, twin / camera / capture status), search, and a getting-started strip. */
export default function SpacesPage() {
  const spaces = useAsync(() => api.get<Space[]>("/spaces"), []);
  const can = useAuth((s) => s.can);
  const [creating, setCreating] = useState(false);
  const [q, setQ] = useState("");
  const [guideHidden, hideGuide] = useGettingStarted();
  const all = spaces.data || [];
  const needle = q.trim().toLowerCase();
  const list = all.filter((s) => !needle || `${s.name} ${s.address || ""}`.toLowerCase().includes(needle));
  const canCreate = can("space:create");
  const showGuide = !!spaces.data && all.length <= 3 && !guideHidden;
  return (
    <div className="page spaces-page">
      <PageHeader title="Your spaces" icon={<LayoutGrid />}
        subtitle="Every room, store and venue you're turning into a living 3D twin."
        actions={<>
          {all.length > 0 && (
            <div className="input-icon search-pill">
              <Search aria-hidden="true" />
              <input type="search" placeholder="Search spaces…" aria-label="Search spaces" value={q} onChange={(e) => setQ(e.target.value)} />
              {q && <IconButton icon={<X />} label="Clear search" variant="ghost" size="sm" className="input-action" onClick={() => setQ("")} />}
            </div>
          )}
          {canCreate && <button type="button" className="btn primary" onClick={() => setCreating(true)}><Plus />New space</button>}
        </>} />
      {showGuide && <GettingStarted onDismiss={hideGuide} onNewSpace={canCreate && all.length > 0 ? () => setCreating(true) : undefined} />}
      <ErrorBox error={spaces.error} retry={spaces.reload} />
      {spaces.loading && !spaces.data ? (
        <div className="space-grid" aria-busy="true" aria-label="Loading spaces">
          {[0, 1, 2].map((i) => (
            <div key={i} className="card space-card skeleton-card">
              <Skeleton height={124} radius={0} />
              <div className="space-card-body"><Skeleton width="70%" height={20} /><Skeleton width="50%" height={14} /><Skeleton width="80%" height={26} radius={999} /></div>
            </div>
          ))}
        </div>
      ) : spaces.data && all.length === 0 ? (
        <div className="card">
          <EmptyState art={<Orbi mood="wave" size={110} />} title="No spaces yet"
            actions={<>
              {canCreate && <button type="button" className="btn primary" onClick={() => setCreating(true)}><Plus />Create your first space</button>}
              <Link className="btn holo" to="/samples"><Sparkles />Try real samples</Link>
            </>}>
            A space is a room, store or venue. Create one, then capture it with photos, a video or your phone.
          </EmptyState>
        </div>
      ) : spaces.data && list.length === 0 ? (
        <div className="card">
          <EmptyState art="orbi" title={`No spaces match “${q.trim()}”`} actions={<button type="button" className="btn" onClick={() => setQ("")}>Clear the search</button>}>
            Try part of the name or the address.
          </EmptyState>
        </div>
      ) : (
        <div className="space-grid stagger">
          {list.map((s, i) => <SpaceCard key={s.id} space={s} index={i} />)}
        </div>
      )}
      {creating && <SpaceForm onClose={() => setCreating(false)} onSaved={() => spaces.reload()} />}
    </div>
  );
}
