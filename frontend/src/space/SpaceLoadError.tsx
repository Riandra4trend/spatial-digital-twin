import { ArrowLeft } from "lucide-react";
import { Link } from "react-router-dom";

import { ApiError } from "../api/client";
import { Orbi } from "../components/brand";
import { EmptyState, ErrorBox } from "../components/ui";

/** The space could not be loaded: a friendly "not found" for 404/403, otherwise the error with a retry. */
export function SpaceLoadError({ error, retry }: { error: unknown; retry: () => void }) {
  const missing = error instanceof ApiError && (error.status === 404 || error.status === 403);
  return (
    <div className="page">
      {missing ? (
        <div className="card">
          <EmptyState art={<Orbi mood="sad" size={104} />} title="We can't find this space"
            actions={<Link className="btn primary" to="/"><ArrowLeft />Back to your spaces</Link>}>
            It may have been deleted, or it belongs to another organisation.
          </EmptyState>
        </div>
      ) : (
        <ErrorBox error={error} retry={retry} />
      )}
    </div>
  );
}
