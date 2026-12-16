import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";

import {
  api,
  type BulkConfirmRequest,
  type CaseCreate,
  type CaseTriageRequest,
  type ClientIntake,
  type ReviewCreate,
  type RunProgress,
  unwrap,
} from "./client";
import type { paths } from "./schema";

const ACTIVE = new Set(["QUEUED", "RUNNING"]);

/** Starts a full assessment; a fresh key per click, the server dedupes retries of the same key. */
export function useStartRun() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (caId: string) =>
      unwrap(
        await api.POST("/api/v1/cases/{ca_id}/runs", {
          params: { path: { ca_id: caId }, header: { "Idempotency-Key": crypto.randomUUID() } },
        }),
      ),
    onSuccess: () => client.invalidateQueries({ queryKey: ["cases"] }),
  });
}

/**
 * Live run progress: Server-Sent Events push each change; if the stream is unavailable or
 * drops, the query polls /status while the run is queued/running. Both stop at COMPLETED/FAILED.
 */
export function useRunStatus(caId: string, runId: string) {
  const client = useQueryClient();
  const queryKey = useMemo(() => ["run-status", caId, runId], [caId, runId]);
  const [live, setLive] = useState(false);

  useEffect(() => {
    if (typeof EventSource === "undefined") return;
    const url = `/api/v1/cases/${encodeURIComponent(caId)}/runs/${encodeURIComponent(runId)}/events`;
    const source = new EventSource(url);
    source.addEventListener("progress", (event) => {
      setLive(true);
      client.setQueryData(queryKey, JSON.parse((event as MessageEvent<string>).data) as RunProgress);
    });
    // The server closes the stream when the run ends; the browser would then reconnect.
    source.onerror = () => {
      source.close();
      setLive(false);
    };
    return () => source.close();
  }, [caId, runId, client, queryKey]);

  const status = useQuery({
    queryKey,
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/cases/{ca_id}/runs/{run_id}/status", {
          params: { path: { ca_id: caId, run_id: runId } },
        }),
      ),
    refetchInterval: (query) =>
      !live && ACTIVE.has(query.state.data?.status ?? "QUEUED") ? 1500 : false,
  });
  // The history list says "Đang phân tích" until it is read again.
  const ended = status.data ? !ACTIVE.has(status.data.status) : false;
  useEffect(() => {
    if (ended) void client.invalidateQueries({ queryKey: ["cases"] });
  }, [ended, client]);
  return status;
}

export function useHealth() {
  return useQuery({
    queryKey: ["health"],
    queryFn: async () => unwrap(await api.GET("/health")),
    retry: false,
    refetchInterval: 30_000,
  });
}

export type CaseQuery = NonNullable<paths["/api/v1/cases"]["get"]["parameters"]["query"]>;

/** History list; filters and sort run server-side, nothing is re-assessed. */
export function useCases(query: CaseQuery = {}) {
  return useQuery({
    queryKey: ["cases", query],
    queryFn: async () => unwrap(await api.GET("/api/v1/cases", { params: { query } })),
    placeholderData: (previous) => previous,
  });
}

/** Multipart upload; the server sniffs the type and answers 413/415 for bad files. */
export function useUploadContract() {
  return useMutation({
    mutationFn: async ({ file, title }: { file: File; title?: string }) => {
      const form = new FormData();
      form.append("file", file);
      if (title) form.append("ten_tai_lieu", title);
      return unwrap(
        await api.POST("/api/v1/contracts", {
          // Typed as JSON by the generator; send the FormData as-is.
          body: form as never,
          bodySerializer: (body) => body as unknown as FormData,
        }),
      );
    },
  });
}

export function useCreateCase() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (body: CaseCreate) =>
      unwrap(await api.POST("/api/v1/cases", { body })),
    onSuccess: () => client.invalidateQueries({ queryKey: ["cases"] }),
  });
}

/** A run turns COMPLETED a moment before its report is stored, so an empty list is re-asked
 * for a short while instead of being cached as "no report". */
export function useRunReports(caId: string, runId: string, enabled = true) {
  return useQuery({
    enabled,
    queryKey: ["run-reports", caId, runId],
    refetchInterval: (query) =>
      query.state.data?.total === 0 && query.state.dataUpdateCount < 20 ? 1000 : false,
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/cases/{ca_id}/runs/{run_id}/reports", {
          params: { path: { ca_id: caId, run_id: runId } },
        }),
      ),
  });
}

/** Names for the report's legal-basis IDs, from the knowledge snapshot the report pinned. */
/** Plain-language requirement names; screens fall back to the code while it loads or fails. */
export function useRequirementNames(baoCaoId: string) {
  return useQuery({
    queryKey: ["requirement-names", baoCaoId],
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/reports/{bao_cao_id}/requirements", {
          params: { path: { bao_cao_id: baoCaoId } },
        }),
      ),
    staleTime: Infinity,
    retry: false,
  });
}

export function useLegalBasis(baoCaoId: string) {
  return useQuery({
    queryKey: ["legal-basis", baoCaoId],
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/reports/{bao_cao_id}/legal-basis", {
          params: { path: { bao_cao_id: baoCaoId } },
        }),
      ),
    staleTime: Infinity,
    retry: false,
  });
}

/** One law opened for reading: full text, validity and related documents of the pinned snapshot. */
export function useLegalSource(baoCaoId: string, legalId: string) {
  return useQuery({
    queryKey: ["legal-source", baoCaoId, legalId],
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/reports/{bao_cao_id}/legal-basis/{legal_id}", {
          params: { path: { bao_cao_id: baoCaoId, legal_id: legalId } },
        }),
      ),
    staleTime: Infinity,
    retry: false,
  });
}

/** Pinned run inputs/outputs (chunks for the evidence viewer); fetched only when needed. */
export function useRunResults(caId: string, runId: string, enabled: boolean) {
  return useQuery({
    enabled,
    queryKey: ["run-results", caId, runId],
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/cases/{ca_id}/runs/{run_id}/results", {
          params: { path: { ca_id: caId, run_id: runId } },
        }),
      ),
    staleTime: Infinity,
    retry: false,
  });
}

export function useReport(baoCaoId: string, enabled = true) {
  return useQuery({
    enabled,
    queryKey: ["report", baoCaoId],
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/reports/{bao_cao_id}", {
          params: { path: { bao_cao_id: baoCaoId } },
        }),
      ),
  });
}

/** Current session; 401 means AUTH_MODE=on and nobody is signed in. */
export function useSession() {
  return useQuery({
    queryKey: ["session"],
    queryFn: async () => unwrap(await api.GET("/api/v1/auth/me")),
    retry: false,
    staleTime: 5 * 60_000,
  });
}

export type Credentials = { email: string; password: string; displayName?: string };

/** Sign in, or create a client account when a name is given; both start the session. */
export function useLogin() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async ({ email, password, displayName }: Credentials) =>
      displayName === undefined
        ? unwrap(await api.POST("/api/v1/auth/login", { body: { user_id: email, password } }))
        : unwrap(
            await api.POST("/api/v1/auth/register", {
              body: { display_name: displayName, email, password },
            }),
          ),
    onSuccess: (session) => {
      client.removeQueries({ predicate: (query) => query.queryKey[0] !== "session" });
      client.setQueryData(["session"], session);
    },
  });
}

export function useLogout() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async () => {
      await api.POST("/api/v1/auth/logout");
    },
    // Drop everything the previous user loaded; /auth/me then answers 401 → login page.
    onSettled: () => {
      client.removeQueries({ predicate: (query) => query.queryKey[0] !== "session" });
      return client.invalidateQueries({ queryKey: ["session"] });
    },
  });
}

/** Each reviewable finding of a run with the hash the next review must quote. */
export function useReviewState(caId: string, runId: string, enabled = true) {
  return useQuery({
    enabled,
    queryKey: ["review-state", caId, runId],
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/cases/{ca_id}/runs/{run_id}/review-state", {
          params: { path: { ca_id: caId, run_id: runId } },
        }),
      ),
    staleTime: 0,
  });
}

/** Append-only C12 history of a run (oldest first). */
export function useReviews(caId: string, runId: string, enabled = true) {
  return useQuery({
    enabled,
    queryKey: ["reviews", caId, runId],
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/cases/{ca_id}/runs/{run_id}/reviews", {
          params: { path: { ca_id: caId, run_id: runId }, query: { page_size: 100 } },
        }),
      ),
    staleTime: 0,
  });
}

export function useAddReview(caId: string, runId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (body: ReviewCreate) =>
      unwrap(
        await api.POST("/api/v1/cases/{ca_id}/runs/{run_id}/reviews", {
          params: { path: { ca_id: caId, run_id: runId } },
          body,
        }),
      ),
    // Success or a stale hash: either way the reviewer needs the latest state.
    onSettled: () => {
      void client.invalidateQueries({ queryKey: ["review-state", caId, runId] });
      void client.invalidateQueries({ queryKey: ["reviews", caId, runId] });
    },
  });
}

/** New report version carrying the current review layer (same content → same version). */
export function useRebuildReport(caId: string, runId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST("/api/v1/cases/{ca_id}/runs/{run_id}/reports", {
          params: { path: { ca_id: caId, run_id: runId } },
        }),
      ),
    onSuccess: () => client.invalidateQueries({ queryKey: ["run-reports", caId, runId] }),
  });
}

export function usePublishReport() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async ({
      baoCaoId,
      revision,
      note,
    }: {
      baoCaoId: string;
      revision: string;
      note?: string;
    }) =>
      unwrap(
        await api.POST("/api/v1/reports/{bao_cao_id}/publish", {
          params: { path: { bao_cao_id: baoCaoId } },
          body: { expected_review_revision: revision, lawyer_summary_note: note?.trim() || null },
        }),
      ),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["cases"] });
      void client.invalidateQueries({ queryKey: ["review-queue"] });
      void client.invalidateQueries({ queryKey: ["review-request"] });
    },
  });
}

/** Confirms a whole non-adverse group at once; violations and high risks are never included. */
export function useBulkConfirm(caId: string, runId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (body: BulkConfirmRequest) =>
      unwrap(
        await api.POST("/api/v1/cases/{ca_id}/runs/{run_id}/reviews/bulk-confirm", {
          params: { path: { ca_id: caId, run_id: runId } },
          body,
        }),
      ),
    onSettled: () => {
      void client.invalidateQueries({ queryKey: ["review-state", caId, runId] });
      void client.invalidateQueries({ queryKey: ["reviews", caId, runId] });
    },
  });
}

// ---------- B2B2C portal ----------

/** Public sign-in options (Google button), readable before anyone signs in. */
export function useAuthConfig() {
  return useQuery({
    queryKey: ["auth-config"],
    queryFn: async () => unwrap(await api.GET("/api/v1/auth/config")),
    retry: false,
    staleTime: Infinity,
  });
}

/** The case's latest lawyer-review request; null while it is still a private draft. */
export function useReviewRequest(caId: string, enabled = true) {
  return useQuery({
    enabled: enabled && !!caId,
    queryKey: ["review-request", caId],
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/cases/{ca_id}/review-request", {
          params: { path: { ca_id: caId } },
        }),
      ) ?? null,
    staleTime: 15_000,
  });
}

function invalidatePortal(client: ReturnType<typeof useQueryClient>) {
  void client.invalidateQueries({ queryKey: ["review-request"] });
  void client.invalidateQueries({ queryKey: ["review-queue"] });
  void client.invalidateQueries({ queryKey: ["cases"] });
  void client.invalidateQueries({ queryKey: ["notifications"] });
}

export function useSubmitReviewRequest(caId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (body: {
      run_id?: string;
      client_note: string;
      consent_shared: boolean;
      client_intake?: ClientIntake;
    }) =>
      unwrap(
        await api.POST("/api/v1/cases/{ca_id}/review-requests", {
          params: { path: { ca_id: caId } },
          body,
        }),
      ),
    onSuccess: () => invalidatePortal(client),
  });
}

export function useTriageCase(caId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (body: CaseTriageRequest) =>
      unwrap(
        await api.POST("/api/v1/cases/{ca_id}/triage", {
          params: { path: { ca_id: caId } },
          body,
        }),
      ),
    onSuccess: () => {
      invalidatePortal(client);
      void client.invalidateQueries({ queryKey: ["report"] });
    },
  });
}

export type ReviewQueueQuery = NonNullable<
  paths["/api/v1/review-requests"]["get"]["parameters"]["query"]
>;

export function useReviewQueue(query: ReviewQueueQuery = {}, enabled = true) {
  return useQuery({
    enabled,
    queryKey: ["review-queue", query],
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/review-requests", { params: { query } })),
    placeholderData: (previous) => previous,
    refetchInterval: 60_000,
  });
}

export function useAcceptReviewRequest() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async ({ requestId, note }: { requestId: string; note?: string }) =>
      unwrap(
        await api.POST("/api/v1/review-requests/{request_id}/accept", {
          params: { path: { request_id: requestId } },
          body: { conflict_check_note: note?.trim() || null },
        }),
      ),
    onSuccess: () => invalidatePortal(client),
  });
}

export function useDeclineReviewRequest() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async ({ requestId, reason }: { requestId: string; reason: string }) =>
      unwrap(
        await api.POST("/api/v1/review-requests/{request_id}/decline", {
          params: { path: { request_id: requestId } },
          body: { reason: reason.trim() },
        }),
      ),
    onSuccess: () => invalidatePortal(client),
  });
}

/** The signed-in user's notifications; polled so the bell updates without a reload. */
export function useNotifications(enabled = true) {
  return useQuery({
    enabled,
    queryKey: ["notifications"],
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/notifications", { params: { query: { limit: 30 } } })),
    refetchInterval: 30_000,
    retry: false,
  });
}

export function useMarkNotificationRead() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (notificationId: string) =>
      unwrap(
        await api.POST("/api/v1/notifications/{notification_id}/read", {
          params: { path: { notification_id: notificationId } },
        }),
      ),
    onSuccess: () => client.invalidateQueries({ queryKey: ["notifications"] }),
  });
}

export function useMarkAllNotificationsRead() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async () => unwrap(await api.POST("/api/v1/notifications/read-all")),
    onSuccess: () => client.invalidateQueries({ queryKey: ["notifications"] }),
  });
}
