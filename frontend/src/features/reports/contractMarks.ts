import { useMemo } from "react";

import type { CriterionResult, ReportContent, ReportRecord } from "../../shared/api/client";
import { useRunResults } from "../../shared/api/queries";
import { useWorkspaceMode } from "../../shared/auth";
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

/** A quoted piece of the contract, with its exact place in the stored text. */
export type MarkPart = {
  page: number;
  pageEnd: number;
  quote: string;
  doanId: string;
  start?: number;
  /** Position in the whole contract. */
  order: number;
};

/** Places of the contract that lead to the same rules: one thing to the reader. */
export type ContractMark = {
  id: string;
  tone: Bucket;
  /** In contract order; a place has more than one piece when a heading is quoted apart. */
  places: MarkPart[][];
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

const ARTICLE = /^\s*(?:Điều|ĐIỀU)\s+\d+[a-zđ]?\s*[.:]/u;
const isHeading = (quote: string) =>
  ARTICLE.test(quote) && quote.length <= 120 && !quote.trim().includes("\n");

const ruleOf = (check: MarkCheck) => check.requirement ?? check.key;

/** Every place one rule rests on, whichever other rules share it. */
export const placesOf = (marks: ContractMark[], rule: string): MarkPart[][] =>
  marks
    .filter((m) => m.checks.some((c) => ruleOf(c) === rule))
    .flatMap((m) => m.places)
    .sort((a, b) => a[0]!.order - b[0]!.order);

/** One entry per rule; two checks of a rule keep both explanations. */
function joinChecks(checks: MarkCheck[]): MarkCheck[] {
  const byRule = new Map<string, MarkCheck>();
  for (const check of checks) {
    const known = byRule.get(ruleOf(check));
    if (!known) byRule.set(ruleOf(check), check);
    else if (!known.note.includes(check.note) && known.note.length + check.note.length < 320)
      byRule.set(ruleOf(check), { ...known, note: `${known.note} ${check.note}` });
  }
  return [...byRule.values()].sort(byUrgency);
}

/**
 * Whether a piece goes on from the one before it: they touch or overlap in the text, and rest on
 * the same rules, or the first is the heading of the clause and shares one of them. Anything
 * looser would join the whole contract through a rule that cites every clause.
 */
function goesOn(before: ContractMark, next: ContractMark, texts: Map<string, ChunkText>): boolean {
  const a = before.places[0]!.at(-1)!;
  const b = next.places[0]![0]!;
  const [from, to] = [texts.get(a.doanId)!, texts.get(b.doanId)!];
  if (isHeading(b.quote)) return false;
  const end = (a.start ?? 0) + a.quote.length;
  const between =
    from === to
      ? from.noi_dung.slice(end, b.start ?? 0)
      : to.i === from.i + 1
        ? from.noi_dung.slice(end) + to.noi_dung.slice(0, b.start ?? 0)
        : null;
  if (between === null || between.trim()) return false;
  const rules = (m: ContractMark) => new Set(m.checks.map(ruleOf));
  const [x, y] = [rules(before), rules(next)];
  const shared = [...y].filter((rule) => x.has(rule)).length;
  if (isHeading(a.quote)) return shared > 0;
  return shared === x.size && shared === y.size;
}

type ChunkText = { noi_dung: string; i: number };

/** Pieces in contract order → what the reader can pick: places with the same rules are one. */
export function joinMarks(pieces: ContractMark[], texts: Map<string, ChunkText>): ContractMark[] {
  const passages: ContractMark[] = [];
  for (const piece of pieces) {
    const before = passages.at(-1);
    if (before && goesOn(before, piece, texts)) {
      before.places[0]!.push(...piece.places[0]!);
      before.checks.push(...piece.checks);
    } else passages.push({ ...piece, places: [[...piece.places[0]!]], checks: [...piece.checks] });
  }
  const same = new Map<string, ContractMark>();
  for (const passage of passages) {
    const rules = [...new Set(passage.checks.map(ruleOf))].sort().join(" ");
    const known = same.get(rules);
    if (known) {
      known.places.push(...passage.places);
      known.checks.push(...passage.checks);
    } else same.set(rules, passage);
  }
  return [...same.values()].map((mark) => {
    const checks = joinChecks(mark.checks);
    return { ...mark, checks, tone: checks[0]!.tone };
  });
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
  const client = useWorkspaceMode() === "client";
  return useMemo(() => {
    const chunks = new Map((results.data?.chunks ?? []).map((c, i) => [c.doan_id, { ...c, i }]));
    const rows = new Map(
      bucketRows(content, buildIndex(content), client).map((r) => [r.requirement.yeu_cau_ca_id, r]),
    );
    const marks = new Map<string, ContractMark>();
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
        if (!known.checks.some((c) => c.key === check.key)) known.checks.push(check);
        return;
      }
      marks.set(id, {
        id,
        places: [
          [
            {
              page: chunk.page_start,
              pageEnd: chunk.page_end,
              quote,
              doanId,
              start: start ?? undefined,
              order: chunk.i * 1e6 + (start ?? 0),
            },
          ],
        ],
        tone: check.tone,
        checks: [check],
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
          c.finding === "SATISFIED" && row.bucket !== "ok"
            ? row.reason
            : c.finding !== "SATISFIED" && row.bucket === "ok"
              ? "Luật sư đã xem và kết luận quy định này đạt."
              : noteOf(c, presentation),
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
    const order = (m: ContractMark) => m.places[0]![0]!.order;
    return joinMarks([...marks.values()].sort((a, b) => order(a) - order(b)), chunks);
  }, [content, results.data, presentation, client]);
}
