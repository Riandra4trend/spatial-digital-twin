import { House, LucideProvider, RotateCw } from "lucide-react";
import { Component, lazy, Suspense, useEffect, useRef, type ErrorInfo, type ReactNode } from "react";
import { createBrowserRouter, Navigate, Outlet, RouterProvider, useLocation } from "react-router-dom";

import { AppShell } from "./components/AppShell";
import { Orbi } from "./components/brand";
import { EmptyState, Loading, Toasts } from "./components/ui";
import LoginPage from "./pages/LoginPage";
import SpacesPage from "./pages/SpacesPage";
import { useAuth } from "./store/auth";
import { toast } from "./store/toast";

const SpacePage = lazy(() => import("./pages/SpacePage"));
const CapturePage = lazy(() => import("./pages/CapturePage"));
const CamerasPage = lazy(() => import("./pages/CamerasPage"));
const LivePage = lazy(() => import("./pages/LivePage"));
const SimulationPage = lazy(() => import("./pages/SimulationPage"));
const PipelineLabPage = lazy(() => import("./pages/PipelineLabPage"));
const EditorPage = lazy(() => import("./pages/EditorPage"));
const ComparePage = lazy(() => import("./pages/ComparePage"));
const ReviewPage = lazy(() => import("./pages/ReviewPage"));
const SamplesPage = lazy(() => import("./pages/SamplesPage"));
const AdminPage = lazy(() => import("./pages/AdminPage"));
const SharedPage = lazy(() => import("./pages/SharedPage"));
const DeviceCameraPage = lazy(() => import("./pages/DeviceCameraPage"));
// Design-system gallery at /dev/ui, development builds only (dropped from production bundles).
const UiGalleryPage = import.meta.env.DEV ? lazy(() => import("./pages/UiGalleryPage")) : null;

/** A lazy chunk that no longer exists (the app was rebuilt while this tab was open). */
const isStaleChunk = (e: Error) => /dynamically imported module|Importing a module script failed|error loading dynamically imported/i.test(e.message);

/** Catches render errors; `resetKey` (the path) clears the error when the user navigates elsewhere. */
class ErrorBoundary extends Component<{ children: ReactNode; resetKey?: string }, { error: Error | null }> {
  state = { error: null as Error | null };
  static getDerivedStateFromError(error: Error) {
    return { error };
  }
  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error(error, info.componentStack);
  }
  componentDidUpdate(prev: { resetKey?: string }) {
    if (this.state.error && prev.resetKey !== this.props.resetKey) this.setState({ error: null });
  }
  render() {
    const { error } = this.state;
    if (!error) return this.props.children;
    const stale = isStaleChunk(error);
    return (
      <div className="page">
        <div className="card">
          <EmptyState art={<Orbi mood="sad" size={104} />} title={stale ? "A new version is ready" : "Something went wrong"}
            actions={<>
              <button type="button" className="btn primary" onClick={() => window.location.reload()}><RotateCw />Reload</button>
              {!stale && <a className="btn" href="/"><House />Go to spaces</a>}
            </>}>
            {stale ? "The app was updated while this page was open. Reload to continue." : <span className="mono small">{error.message}</span>}
          </EmptyState>
        </div>
      </div>
    );
  }
}

function Root() {
  return (
    <>
      <ErrorBoundary>
        <Suspense fallback={<Loading />}><Outlet /></Suspense>
      </ErrorBoundary>
      <Toasts />
    </>
  );
}

/** Signed-in area: the app shell around the page. */
function RequireAuth() {
  const token = useAuth((s) => s.token);
  const loc = useLocation();
  if (!token) return <Navigate to="/login" replace state={{ from: loc.pathname + loc.search }} />;
  return (
    <AppShell>
      <ErrorBoundary resetKey={loc.pathname}>
        <Suspense fallback={<Loading />}><Outlet /></Suspense>
      </ErrorBoundary>
    </AppShell>
  );
}

/** Role-gated routes: without `perm` the user is sent home with a short explanation. */
function RequirePermission({ perm, area }: { perm: string; area: string }) {
  const allowed = useAuth((s) => s.can(perm));
  const told = useRef(false);
  useEffect(() => {
    if (allowed || told.current) return;
    told.current = true;
    toast.info(`${area} is only available to admins and managers.`);
  }, [allowed, area]);
  return allowed ? <Outlet /> : <Navigate to="/" replace />;
}

const router = createBrowserRouter([
  {
    element: <Root />,
    children: [
      { path: "/login", element: <LoginPage /> },
      { path: "/shared/:token", element: <SharedPage /> },
      // The device camera works with a pairing token (?pair=) as well as a session, so it sits outside RequireAuth.
      { path: "/device/:cameraId", element: <DeviceCameraPage /> },
      {
        element: <RequireAuth />,
        children: [
          { path: "/", element: <SpacesPage /> },
          { path: "/samples", element: <SamplesPage /> },
          { path: "/spaces/:spaceId", element: <SpacePage /> },
          { path: "/spaces/:spaceId/capture", element: <CapturePage /> },
          { path: "/spaces/:spaceId/cameras", element: <CamerasPage /> },
          { path: "/spaces/:spaceId/live", element: <LivePage /> },
          { path: "/spaces/:spaceId/simulation", element: <SimulationPage /> },
          { path: "/scans/:scanId", element: <PipelineLabPage /> },
          { path: "/options/:optionId", element: <EditorPage /> },
          { path: "/twins/:twinId/review", element: <ReviewPage /> },
          { path: "/twins/:twinId/compare", element: <ComparePage /> },
          {
            element: <RequirePermission perm="audit:view" area="Admin" />,
            children: [{ path: "/admin", element: <AdminPage /> }],
          },
          ...(UiGalleryPage ? [{ path: "/dev/ui", element: <UiGalleryPage /> }] : []),
        ],
      },
      { path: "*", element: <Navigate to="/" replace /> },
    ],
  },
]);

export default function App() {
  return (
    <LucideProvider size={18} strokeWidth={1.75}>
      <RouterProvider router={router} />
    </LucideProvider>
  );
}
