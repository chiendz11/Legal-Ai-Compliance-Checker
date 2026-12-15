import type { ReportContent, RequirementResult } from "../../shared/api/client";
import { useWorkspaceMode } from "../../shared/auth";
import { requirementDisplayStatus } from "./assessmentStatus";
import { attentionOf } from "./attention";
import { type Cause, explainRequirement } from "./explain";
import { type ReportIndex, useReportIndex } from "./reportIndex";

/**
 * Where each checked requirement stands, in groups that never overlap: two have an answer, three
 * say who can give one. A client gets those three as one ("open"): who settles a rule is the
 * office's business, and the reason is still written at each rule. Order = order in the chart.
 */
export const BUCKETS = ["attention", "open", "reviewer", "contract", "system", "ok"] as const;
export type Bucket = (typeof BUCKETS)[number];

export const BUCKET_TEXT: Record<Bucket, string> = {
  attention: "Cần xem lại",
  open: "Chưa có kết luận",
  reviewer: "Cần luật sư xác minh",
  contract: "Hợp đồng chưa ghi rõ",
  system: "Hệ thống chưa kiểm tra được",
  ok: "Đạt",
};

// Who can settle a requirement without a conclusion: the contract's author (the contract lacks a
// fact or a clause), a legal reviewer, or nobody yet (a system limit).
const FROM_CONTRACT = new Set<Cause>(["PARTY", "MISSING_FACT", "DATE", "NO_EVIDENCE"]);
const FROM_REVIEWER = new Set<Cause>(["NEEDS_REVIEWER", "AI_PENDING"]);

export type BucketRow = {
  requirement: RequirementResult;
  bucket: Bucket;
  /** One sentence: the result, or why there is none. */
  reason: string;
  fields: string[];
};

/** Every requirement an answer is expected for; nothing is scored again. */
export function useBuckets(content: ReportContent): BucketRow[] {
  return bucketRows(content, useReportIndex(), useWorkspaceMode() === "client");
}

export function bucketRows(
  content: ReportContent,
  index: ReportIndex,
  client: boolean,
): BucketRow[] {
  const points = new Set(attentionOf(content, index).points.map((p) => p.key));
  const rows: BucketRow[] = [];
  for (const requirement of content.compliance.requirement_results) {
    const key = requirement.yeu_cau_ca_id;
    const shown = requirementDisplayStatus(requirement);
    if (!points.has(key) && (shown === "OUTSIDE_REVIEW_SCOPE" || shown === "NOT_TRIGGERED")) continue;
    const why = explainRequirement(
      requirement,
      index.applicableById.get(key),
      index.criteriaByRequirement.get(key) ?? [],
    );
    const bucket: Bucket = points.has(key)
      ? "attention"
      : shown === "COMPLIANT"
        ? "ok"
        : client
          ? "open"
          : FROM_CONTRACT.has(why.cause)
            ? "contract"
            : FROM_REVIEWER.has(why.cause)
              ? "reviewer"
              : "system";
    rows.push({ requirement, bucket, reason: why.text, fields: why.fields ?? [] });
  }
  return rows;
}

export function countBuckets(rows: BucketRow[]): Record<Bucket, number> {
  const counts: Record<Bucket, number> = { attention: 0, open: 0, reviewer: 0, contract: 0, system: 0, ok: 0 };
  for (const row of rows) counts[row.bucket] += 1;
  return counts;
}
