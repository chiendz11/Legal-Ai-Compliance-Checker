import { useMemo } from "react";

import type { CriterionResult, ReportContent, ReportRecord } from "../../shared/api/client";
import { useRunResults } from "../../shared/api/queries";
import { type Bucket, BUCKETS, bucketRows } from "./buckets";
import { checksWholeContract, explainCriterion } from "./explain";
import { passageNote } from "./plainText";
import { buildIndex, criterionText } from "./reportIndex";

type ReportPresentation = ReportRecord["presentation"];

/** One rule that rests on a passage, with its result in a sentence or two. */
export type MarkCheck = {
  key: string;
  tone: Bucket;
  title: string;
  note: string;
  /** Where it is in the report: the requirement, its check, or the cited law's finding. */
  requirement?: string;
  criterion?: string;
  citation?: string;
};

/** One passage of the contract a result rests on, to colour in the original file. */
export type ContractMark = {
  id: string;
  tone: Bucket;
  page: number;
  pageEnd: number;
  quote: string;
  /** Exact place in the stored text. */
  doanId: string;
  start?: number;
  /** The rules that rest on this passage, most urgent first. */
  checks: MarkCheck[];
};

/** Order of the groups in the report's chart, the most urgent first. */
const byUrgency = (a: { tone: Bucket }, b: { tone: Bucket }) =>
  BUCKETS.indexOf(a.tone) - BUCKETS.indexOf(b.tone);

function noteOf(c: CriterionResult, presentation: ReportPresentation | null | undefined): string {
  if (c.finding === "UNKNOWN") {
    const reason = explainCriterion(c);
    return (
      passageNote(c.uncertainty_reason?.match(/has not been reviewed:\s*(.+)/s)?.[1] ?? reason) ??
      "AI đã đọc đoạn này nhưng chưa kết luận được."
    );
  }
  return (
    passageNote(presentation?.criteria[c.ket_qua_id]?.explanation ?? c.giai_thich) ??
    (c.finding === "SATISFIED"
      ? "Đoạn này đáp ứng yêu cầu."
      : c.finding === "MISSING"
        ? "Đoạn này thiếu nội dung mà quy định yêu cầu."
        : "Đoạn này có dấu hiệu trái quy định.")
  );
}

/**
 * Every quoted passage behind a stored result, in contract order. Same passage used by several
 * rules = one mark with the most urgent colour. A rule has the group, and so the colour, it has in
 * the report beside the contract. Offsets come from the run's pinned chunks.
 */
export function useContractMarks(
  content: ReportContent,
  runId: string,
  enabled: boolean,
  presentation: ReportPresentation | null | undefined,
): ContractMark[] {
  const results = useRunResults(content.case.ca_id, runId, enabled);
  return useMemo(() => {
    const chunks = new Map((results.data?.chunks ?? []).map((c, i) => [c.doan_id, { ...c, i }]));
    const rows = new Map(
      bucketRows(content, buildIndex(content)).map((r) => [r.requirement.yeu_cau_ca_id, r]),
    );
    const marks = new Map<string, ContractMark & { order: number }>();
    const add = (
      doanId: string,
      start: number | null | undefined,
      quote: string,
      check: MarkCheck,
    ) => {
      const chunk = chunks.get(doanId);
      if (!chunk || !quote.trim()) return;
      const id = `${doanId}:${start ?? 0}:${quote.length}`;
      const known = marks.get(id);
      if (known) {
        // One line per rule, also when several of its checks quote the same passage.
        const same = (c: MarkCheck) =>
          c.key === check.key || (!!c.requirement && c.requirement === check.requirement);
        if (!known.checks.some(same)) known.checks.push(check);
        return;
      }
      marks.set(id, {
        id,
        page: chunk.page_start,
        pageEnd: chunk.page_end,
        quote,
        doanId,
        start: start ?? undefined,
        tone: check.tone,
        checks: [check],
        order: chunk.i * 1e6 + (start ?? 0),
      });
    };
    for (const c of content.compliance.criterion_results) {
      if (c.excluded || checksWholeContract(c)) continue;
      const row = rows.get(c.yeu_cau_ca_id);
      if (!row) continue; // not assessed in this review, so not in the report either
      const failed = c.finding === "VIOLATED" || c.finding === "MISSING";
      // The card of a failed rule is about its failed checks only.
      if (row.bucket === "attention" && !failed) continue;
      const check: MarkCheck = {
        key: c.ket_qua_id,
        tone: row.bucket,
        title: criterionText(c),
        // A met check of a rule still open: say why the rule is open, as the report does.
        note:
          c.finding === "SATISFIED" && row.bucket !== "ok" ? row.reason : noteOf(c, presentation),
        requirement: c.yeu_cau_ca_id,
        criterion: c.ket_qua_id,
      };
      for (const e of c.evidence ?? [])
        add(e.doan_id, e.ky_tu_bat_dau, e.trich_dan, check);
    }
    const cited = new Map(content.citation_validation.citations.map((c) => [c.vien_dan_id, c]));
    for (const f of content.citation_validation.findings) {
      if (f.status !== "INVALID" && f.status !== "STALE") continue;
      const citation = cited.get(f.vien_dan_id);
      for (const e of citation?.evidence ?? [])
        add(
          e.doan_id,
          e.ky_tu_bat_dau,
          e.mention_text ?? citation?.raw_text ?? "",
          {
            key: f.finding_id,
            tone: "attention",
            title: "Văn bản pháp luật hợp đồng viện dẫn",
            note:
              f.status === "STALE"
                ? "Văn bản được viện dẫn đã hết hiệu lực hoặc đã bị thay thế."
                : "Văn bản được viện dẫn không đúng hoặc không tìm thấy.",
            citation: f.finding_id,
          },
        );
    }
    for (const mark of marks.values()) {
      mark.checks.sort(byUrgency);
      mark.tone = mark.checks[0]?.tone ?? mark.tone;
    }
    return [...marks.values()].sort((a, b) => a.order - b.order);
  }, [content, results.data, presentation]);
}
