import { createContext, useContext } from "react";

import type { ReportContent } from "../../shared/api/client";
import type { ReportPresentation } from "./assessmentStatus";

type Values = Record<string, string>;
/** What a lawyer changed: kind of result → its id → the fields with their new values. */
export type LawyerEdits = Record<string, Record<string, Values>>;

const UNMET = ["NON_COMPLIANT", "PARTIAL"];
const FAILED = ["VIOLATED", "MISSING"];
const BAD_CITATION = ["INVALID", "STALE"];

export function editsOf(content: ReportContent): LawyerEdits {
  const review = (content.audit as { review?: { effective?: LawyerEdits } }).review;
  return review?.effective ?? {};
}

export const countEdits = (edits: LawyerEdits) =>
  Object.values(edits).reduce((n, targets) => n + Object.keys(targets).length, 0);

const apply = <T>(rows: T[], key: keyof T, edits: Record<string, Values> = {}): T[] =>
  rows.map((row) => {
    const values = edits[String(row[key])];
    return values ? { ...row, ...values } : row;
  });

const overturned = (edits: Record<string, Values> = {}, field: string, bad: string[]) =>
  new Set(Object.entries(edits).flatMap(([id, v]) => (v[field] && !bad.includes(v[field]) ? [id] : [])));

/**
 * A published report as its readers should see it: the lawyer's edits in place of the machine
 * values. The stored report keeps both; this is a display copy and nothing is scored again. A
 * result the lawyer overturned takes its machine risks with it. The short PDF/Word file does the
 * same (modules/reports/reviewed.py); keep the two in step.
 */
export function reviewedContent(content: ReportContent): ReportContent {
  const edits = editsOf(content);
  if (!countEdits(edits)) return content;
  const { requirement_results, criterion_results } = content.compliance;
  const settledIds = overturned(edits.ket_qua_tuan_thu, "status", UNMET);
  const settled = new Set(
    requirement_results.filter((r) => settledIds.has(r.tuan_thu_id)).map((r) => r.yeu_cau_ca_id),
  );
  const dropped = overturned(edits.ket_qua_tieu_chi, "finding", FAILED);
  for (const c of criterion_results) if (settled.has(c.yeu_cau_ca_id)) dropped.add(c.ket_qua_id);
  const citations = overturned(edits.phat_hien_vien_dan, "status", BAD_CITATION);
  const risks = edits.ket_qua_rui_ro;
  return {
    ...content,
    compliance: {
      ...content.compliance,
      // Once a lawyer set its status, a rule is no longer "not applicable" or "out of scope".
      requirement_results: apply(requirement_results, "tuan_thu_id", edits.ket_qua_tuan_thu).map((r) =>
        edits.ket_qua_tuan_thu?.[r.tuan_thu_id]?.status
          ? {
              ...r,
              requirement_snapshot_json: {
                ...r.requirement_snapshot_json,
                assessment_disposition: undefined,
              },
            }
          : r,
      ),
      criterion_results: apply(criterion_results, "ket_qua_id", edits.ket_qua_tieu_chi),
    },
    citation_validation: {
      ...content.citation_validation,
      findings: apply(content.citation_validation.findings, "finding_id", edits.phat_hien_vien_dan),
    },
    risks: {
      ...content.risks,
      compliance: apply(content.risks.compliance, "ket_qua_rui_ro_id", risks).filter(
        (r) => !dropped.has(r.source.ket_qua_tieu_chi_id ?? ""),
      ),
      citation: apply(content.risks.citation, "ket_qua_rui_ro_id", risks).filter(
        (r) => !citations.has(r.source.citation_finding_id ?? ""),
      ),
    },
    recommendations: apply(content.recommendations, "khuyen_nghi_ca_id", edits.khuyen_nghi_danh_gia),
  };
}

/** The display texts prepared by the server, with the lawyer's own words where there are any. */
export function reviewedPresentation(
  presentation: ReportPresentation | null,
  edits: LawyerEdits,
): ReportPresentation | null {
  if (!presentation || !countEdits(edits)) return presentation;
  const criteria = { ...presentation.criteria };
  for (const [id, v] of Object.entries(edits.ket_qua_tieu_chi ?? {}))
    if (criteria[id] && v.giai_thich) criteria[id] = { ...criteria[id], explanation: v.giai_thich };
  const recommendations = { ...presentation.recommendations };
  for (const [id, v] of Object.entries(edits.khuyen_nghi_danh_gia ?? {}))
    if (recommendations[id] && v.noi_dung)
      recommendations[id] = { ...recommendations[id], text: v.noi_dung };
  const requirements = { ...presentation.requirements };
  for (const [id, v] of Object.entries(edits.ket_qua_tuan_thu ?? {}))
    if (requirements[id] && v.status) requirements[id] = { ...requirements[id], display_status: v.status };
  return { ...presentation, criteria, recommendations, requirements };
}

export const LawyerEditsContext = createContext<LawyerEdits>({});

/** Whether a lawyer changed one of these results, and what they set. */
export function useLawyerEdit() {
  const edits = useContext(LawyerEditsContext);
  return (kind: string, id: string | undefined): Values | undefined =>
    id ? edits[kind]?.[id] : undefined;
}
