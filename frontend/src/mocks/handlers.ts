import { http, HttpResponse } from "msw";

import { attentionOf } from "../features/reports/attention";
import { buildIndex } from "../features/reports/reportIndex";
import type { CaseRecord, Page, ReportRecord } from "../shared/api/client";

// Lazy so each ~600 KB fixture loads only when a mocked route needs it.
const fixtureModules = import.meta.glob<ReportRecord>("./fixtures/*.json", { import: "default" });

let cache: Promise<ReportRecord[]> | undefined;
function fixtures() {
  cache ??= Promise.all(Object.values(fixtureModules).map((load) => load()));
  return cache;
}

function page<T>(items: T[], url: URL): Page<T> {
  const pageNumber = Number(url.searchParams.get("page") ?? 1);
  const pageSize = Number(url.searchParams.get("page_size") ?? 20);
  const start = (pageNumber - 1) * pageSize;
  return {
    items: items.slice(start, start + pageSize),
    page: pageNumber,
    page_size: pageSize,
    total: items.length,
  };
}

function notFound(message: string) {
  return HttpResponse.json(
    { error: { code: "NOT_FOUND", message, details: [] } },
    { status: 404 },
  );
}

/** Offline mode (VITE_API_MOCK=true): serves case/report reads from exported fixtures. */
export const handlers = [
  http.get("/api/v1/auth/me", () =>
    HttpResponse.json({
      actor_id: "MOCK_USER",
      tenant_id: "LOCAL_SOURCE_PDF360",
      display_name: "Mock (chỉ xem)",
      roles: ["viewer"],
      auth_mode: "off",
    }),
  ),

  http.get("/api/v1/auth/config", () =>
    HttpResponse.json({ auth_mode: "off", google_oauth_enabled: false }),
  ),

  http.get("/api/v1/notifications", () => HttpResponse.json({ items: [], unread_count: 0 })),

  // Mock cases are never sent to a lawyer: the review request is always absent.
  http.get("/api/v1/cases/:caId/review-request", () => HttpResponse.json(null)),

  http.get("/api/v1/review-requests", ({ request }) => {
    const url = new URL(request.url);
    return HttpResponse.json({
      ...page([], url),
      summary_counts: { submitted: 0, my_in_review: 0, ready_to_publish: 0, completed_this_month: 0 },
    });
  }),

  http.get("/api/v1/cases", async ({ request }) => {
    const records: CaseRecord[] = (await fixtures()).map((record) => {
      const statuses = record.report.report_json.compliance.requirement_results.map(
        (r) => r.status,
      );
      return {
        case: record.report.report_json.case,
        latest_run_id: record.run_id,
        latest_run_status: "COMPLETED",
        ten_tai_lieu: record.report.report_json.case.hop_dong_id,
        latest_report_id: record.report.bao_cao_id,
        latest_report_status: record.report.report_status,
        review_request_status: "NONE",
        attention_count: attentionOf(
          record.report.report_json,
          buildIndex(record.report.report_json),
        ).total,
        requirement_status_counts: Object.fromEntries(
          [...new Set(statuses)].map((s) => [s, statuses.filter((x) => x === s).length]),
        ),
      };
    });
    return HttpResponse.json(page(records, new URL(request.url)));
  }),

  http.get("/api/v1/cases/:caId/runs/:runId/reports", async ({ params, request }) => {
    const items = (await fixtures()).filter(
      (record) => record.report.ca_id === params.caId && record.run_id === params.runId,
    );
    if (!items.length) return notFound("Run not found in permitted scope");
    return HttpResponse.json(page(items, new URL(request.url)));
  }),

  http.get("/api/v1/reports/:baoCaoId", async ({ params }) => {
    const record = (await fixtures()).find((r) => r.report.bao_cao_id === params.baoCaoId);
    return record ? HttpResponse.json(record) : notFound("Report not found in permitted scope");
  }),
];

export const fixtureCount = Object.keys(fixtureModules).length;
