import { MutationCache, QueryCache, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { BrowserRouter, Route, Routes } from "react-router-dom";

import { AppShell } from "./app/Sidebar";
import { LoginPage } from "./features/auth/LoginPage";
import { CaseListPage } from "./features/cases/CaseListPage";
import { RunPage } from "./features/cases/RunPage";
import { HelpPage } from "./features/help/HelpPage";
import { ReportPage } from "./features/reports/ReportPage";
import { ReviewQueuePage } from "./features/review/ReviewQueuePage";
import { UploadPage } from "./features/upload/UploadPage";
import { useSession } from "./shared/api/queries";
import { isUnauthenticated, useWorkspaceMode } from "./shared/auth";
import { Empty } from "./shared/components/ui";
import { setViewModeFallback } from "./shared/viewMode";

// A 401 while signed in (expired or revoked session) re-checks /auth/me, which brings back the
// login page. Not when already signed out: the session query would refetch itself forever and
// the login form would remount and lose its error.
const recheckSession = (error: unknown) => {
  if (isUnauthenticated(error) && queryClient.getQueryData(["session"]))
    void queryClient.invalidateQueries({ queryKey: ["session"] });
};
const queryClient = new QueryClient({
  queryCache: new QueryCache({
    onError: (error, query) => query.queryKey[0] !== "session" && recheckSession(error),
  }),
  mutationCache: new MutationCache({ onError: recheckSession }),
  defaultOptions: {
    queries: {
      staleTime: 60_000,
      retry: (count, error) => !isUnauthenticated(error) && count < 1,
    },
  },
});

export function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
        <AuthGate>
          <AppShell>
            <WorkspaceRoutes />
          </AppShell>
        </AuthGate>
      </BrowserRouter>
    </QueryClientProvider>
  );
}

/**
 * Two workspaces on one app. Clients get the AI-assistant portal (home = upload hero, simple
 * reports only); the law office gets the review queue, every file and the review desk.
 */
function WorkspaceRoutes() {
  const workspace = useWorkspaceMode();
  setViewModeFallback(workspace === "lawyer" ? "advanced" : "simple");
  const shared = [
    <Route key="run" path="/cases/:caId/runs/:runId" element={<RunPage />} />,
    <Route key="report" path="/reports/:baoCaoId" element={<ReportPage />} />,
    <Route key="help" path="/help" element={<HelpPage />} />,
    <Route key="404" path="*" element={<Empty>Không tìm thấy trang.</Empty>} />,
  ];
  if (workspace === "client")
    return (
      <Routes>
        <Route path="/" element={<UploadPage variant="hero" />} />
        <Route path="/upload" element={<UploadPage variant="hero" />} />
        {shared}
      </Routes>
    );
  return (
    <Routes>
      <Route path="/" element={<ReviewQueuePage />} />
      <Route path="/cases" element={<CaseListPage />} />
      <Route path="/upload" element={<UploadPage variant="office" />} />
      {shared}
    </Routes>
  );
}

/** Login only when the server says so (401); an offline backend still shows the pages. */
function AuthGate({ children }: { children: ReactNode }) {
  const session = useSession();
  if (isUnauthenticated(session.error)) return <LoginPage />;
  if (session.isPending) return <p className="muted small boot">Đang kiểm tra phiên đăng nhập…</p>;
  return <>{children}</>;
}
