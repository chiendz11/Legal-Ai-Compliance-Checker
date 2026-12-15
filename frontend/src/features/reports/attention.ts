import type {
  CriterionResult,
  ReportContent,
  RequirementResult,
  RiskResult,
} from "../../shared/api/client";
import { requirementDisplayStatus } from "./assessmentStatus";
import { SCAN_INCOMPLETE, aiUsage, notRead, scanIncomplete } from "./explain";
import { type ReportIndex, requirementIdOf, useReportIndex, useRequirementGroup } from "./reportIndex";
import { topicTitle } from "./topics";

const FAILED = new Set(["VIOLATED", "MISSING"]);

/** One requirement the reader should look at, with the checks that failed and the risks found. */
export type AttentionPoint = {
  key: string; // yeu_cau_ca_id
  requirement: RequirementResult | undefined;
  criteria: CriterionResult[];
  risks: RiskResult[];
};

export type Attention = {
  points: AttentionPoint[];
  /** Compliance risks whose criterion is not in the report; one point each. */
  looseRisks: RiskResult[];
  /** Risks of the laws the contract itself cites; one point each, kept apart (BRD 8.8, AC-11). */
  citationRisks: RiskResult[];
  total: number;
  anyViolation: boolean;
};

/**
 * The single definition of "điểm cần xem lại", used by the client report, the lawyer's overview,
 * the review screen and the section menu; the case list counts the same way on the server
 * (modules/assessments/cases.py). Several risks of one requirement are one point. Everything is
 * read from stored rows; nothing is scored again.
 */
export function attentionOf(content: ReportContent, index: ReportIndex): Attention {
  const points = new Map<string, AttentionPoint>();
  const unmet = content.compliance.requirement_results
    .filter((r) => r.status === "NON_COMPLIANT" || r.status === "PARTIAL")
    .sort((a, b) => (a.status === b.status ? 0 : a.status === "NON_COMPLIANT" ? -1 : 1));
  for (const r of unmet)
    points.set(r.yeu_cau_ca_id, {
      key: r.yeu_cau_ca_id,
      requirement: r,
      criteria: (index.criteriaByRequirement.get(r.yeu_cau_ca_id) ?? []).filter(
        (c) => !c.excluded && FAILED.has(c.finding),
      ),
      risks: [],
    });
  const looseRisks: RiskResult[] = [];
  for (const risk of content.risks.compliance) {
    const criterion = risk.source.ket_qua_tieu_chi_id
      ? index.criterionById.get(risk.source.ket_qua_tieu_chi_id)
      : undefined;
    if (!criterion) {
      looseRisks.push(risk);
      continue;
    }
    const point = points.get(criterion.yeu_cau_ca_id) ?? {
      key: criterion.yeu_cau_ca_id,
      requirement: index.requirementById.get(criterion.yeu_cau_ca_id),
      criteria: [],
      risks: [],
    };
    if (!point.criteria.includes(criterion)) point.criteria.push(criterion);
    point.risks.push(risk);
    points.set(point.key, point);
  }
  const citationRisks = content.risks.citation;
  // Most serious first; points of one level keep their order (summary.py sorts the same way).
  const ordered = [...points.values()].sort((a, b) => severityRank(a) - severityRank(b));
  return {
    points: ordered,
    looseRisks,
    citationRisks,
    total: points.size + looseRisks.length + citationRisks.length,
    anyViolation: unmet.some((r) => r.status === "NON_COMPLIANT"),
  };
}

type Passage = { doanId: string; start: number; end: number };

/** Separate passages the points quote; a point that quotes nothing asks for one to be added. */
export function countPassages(quoted: Passage[][]): number {
  const sorted = quoted
    .flat()
    .sort((a, b) => (a.doanId < b.doanId ? -1 : a.doanId > b.doanId ? 1 : a.start - b.start));
  let count = quoted.filter((list) => list.length === 0).length;
  let last: Passage | null = null;
  for (const p of sorted) {
    if (last && last.doanId === p.doanId && p.start < last.end) {
      last = { doanId: p.doanId, start: last.start, end: Math.max(last.end, p.end) };
    } else {
      count += 1;
      last = p;
    }
  }
  return count;
}

const SEVERITIES = ["CRITICAL", "HIGH", "MEDIUM", "LOW"];

/** The highest level among the risks found at a point; null when none was rated. */
export function severityOf(point: AttentionPoint): string | null {
  return SEVERITIES.find((code) => point.risks.some((r) => r.severity === code)) ?? null;
}

const severityRank = (point: AttentionPoint) => {
  const rank = SEVERITIES.indexOf(severityOf(point) ?? "");
  return rank < 0 ? SEVERITIES.length : rank;
};

export type Conclusion = {
  attention: Attention;
  ok: number;
  insufficient: number;
  outside: number;
  notTriggered: number;
  /** Requirements with an answer expected: all results but the out-of-scope / not-triggered. */
  assessed: number;
  head: { tone: "good" | "warn" | "bad" | "unknown"; title: string; text: string };
  topicOf: (yeuCauCaId: string) => string | null;
};

/** One conclusion for both roles: same headline, same numbers, whatever the display mode. */
export function useConclusion(content: ReportContent): Conclusion {
  const index = useReportIndex();
  const groupOf = useRequirementGroup();
  const topicOf = (key: string) => {
    const group = groupOf(requirementIdOf(index, key));
    return group ? topicTitle(group) : null;
  };
  const results = content.compliance.requirement_results;
  const shown = results.map(requirementDisplayStatus);
  const count = (code: string) => shown.filter((s) => s === code).length;
  const [ok, insufficient] = [count("COMPLIANT"), count("INSUFFICIENT")];
  const [outside, notTriggered] = [count("OUTSIDE_REVIEW_SCOPE"), count("NOT_TRIGGERED")];
  const attention = attentionOf(content, index);
  const topics = [
    ...new Set(attention.points.map((p) => topicOf(p.key)).filter(Boolean)),
  ].slice(0, 3);

  // Requirements with an answer. "No problem found" means little when few were answered, so the
  // headline says how many (summary.py writes the same words in the short file).
  const concluded = ok + attention.points.length;
  const assessed = results.length - outside - notTriggered;
  const broken = aiUsage(content.compliance.criterion_results).broken;

  const head: Conclusion["head"] =
    results.length === 0
      ? {
          tone: "unknown",
          title: "Chưa có kết quả kiểm tra",
          text: "Lần phân tích này chưa tạo được kết quả. Hãy thử phân tích lại hợp đồng.",
        }
      : attention.total > 0
        ? {
            tone: attention.anyViolation ? "bad" : "warn",
            title: `Hợp đồng có ${attention.total} điểm cần xem lại`,
            text: `${topics.length ? `Liên quan đến: ${topics.join("; ")}. ` : ""}${
              broken
                ? "AI bị lỗi trong lần chạy này nên có thể còn điểm khác chưa phát hiện."
                : insufficient > 0
                  ? `Mới kết luận được ${concluded} trong ${assessed} quy định, nên có thể còn điểm khác.`
                  : "Từng điểm được nêu bên dưới."
            }`,
          }
        : notRead(content) && !broken
          ? {
              tone: "warn",
              title: "AI chưa đọc điều khoản của hợp đồng này",
              text: "Lần phân tích này chưa có kết luận nào. Hãy phân tích lại; nếu vẫn vậy, liên hệ văn phòng.",
            }
        : broken
          ? {
              tone: "warn",
              title: "Phân tích chưa hoàn tất",
              text: "Không kết nối được dịch vụ AI nên hợp đồng chưa được đọc. Đừng dùng kết quả này; hãy phân tích lại khi hệ thống hoạt động.",
            }
        : insufficient > 0
          ? ok > insufficient
            ? {
                tone: "unknown",
                title: "Chưa thấy vấn đề trong phần đã kiểm tra",
                text: `Đã kết luận được ${concluded} trong ${assessed} quy định và đều đạt. Phần còn lại cần xem thêm.`,
              }
            : {
                tone: "unknown",
                title: "Chưa đủ cơ sở để kết luận",
                text: ok
                  ? `Mới kết luận được ${concluded} trong ${assessed} quy định và đều đạt. Điều này chưa có nghĩa là hợp đồng an toàn.`
                  : `Chưa kết luận được quy định nào trong ${assessed} quy định. Điều này không có nghĩa là hợp đồng an toàn.`,
              }
          : ok > 0
            ? {
                tone: "good",
                title: "Chưa phát hiện vấn đề nào",
                text: `Hợp đồng đạt cả ${ok} quy định đã kiểm tra.`,
              }
            : {
                tone: "unknown",
                title: "Không có quy định nào cần kết luận",
                text: "Các quy định được xét đều không áp dụng cho hợp đồng này trong phạm vi đã chọn.",
              };
  // summary.py adds the same sentence to the short file.
  if (results.length > 0 && !broken && scanIncomplete(content))
    head.text = `${head.text} ${SCAN_INCOMPLETE}`;
  return {
    attention,
    ok,
    insufficient,
    outside,
    notTriggered,
    assessed,
    head,
    topicOf,
  };
}
