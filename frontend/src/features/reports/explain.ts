/**
 * Plain-language reasons for the report screens.
 *
 * The modules record their reasoning as technical traces ("UNKNOWN: loai_chu_the=…; party
 * capacity not confirmed", "marker type unverified for every version of this family"). A reader
 * outside the team needs the cause in one Vietnamese sentence and what kind of problem it is
 * (missing contract facts vs. an unfinished legal catalogue vs. AI not run). This only reads the
 * stored statuses and reasons; it never changes a status. The raw trace stays one click away.
 */
import type {
  ApplicableRequirement,
  CriterionResult,
  ReportContent,
  RequirementResult,
} from "../../shared/api/client";
import { fieldLabel } from "../../shared/fieldLabels";
import { stripEngineMarks } from "../../shared/components/ui";
import { label } from "../../shared/labels";
import { requirementDisplayStatus } from "./assessmentStatus";
import { plain } from "./plainText";

export type Cause =
  | "APPLIES"
  | "NOT_APPLICABLE"
  | "PARTY"
  | "MISSING_FACT"
  | "MARKER"
  | "DATE"
  | "NO_AI"
  | "AI_FAILED"
  | "NEEDS_REVIEWER"
  | "OUTSIDE_SCOPE"
  | "NOT_TRIGGERED"
  | "AI_PENDING"
  | "NO_EVIDENCE"
  | "DONE"
  | "OTHER";

/** Title and what to do, for the summary panel. */
export const CAUSES: Record<Cause, { title: string; hint: string }> = {
  APPLIES: { title: "Có áp dụng", hint: "" },
  NOT_APPLICABLE: { title: "Không áp dụng cho hợp đồng này", hint: "" },
  PARTY: {
    title: "Chưa đủ thông tin về các bên và loại giao dịch",
    hint: "Một số luật chỉ áp dụng khi hội đủ nhiều điều kiện cùng lúc (ví dụ bên bán là chủ đầu tư và căn hộ là nhà xây mới). Hợp đồng chưa ghi rõ hết các điều kiện đó. Cần bổ sung hồ sơ hoặc luật sư xác nhận.",
  },
  MISSING_FACT: {
    title: "Hợp đồng thiếu thông tin cần thiết",
    hint: "Hệ thống không tìm thấy các thông tin này trong hợp đồng nên chưa biết quy định có áp dụng không.",
  },
  MARKER: {
    title: "Hệ thống chưa hỗ trợ xác định mốc thời gian",
    hint: "Hệ thống chưa xác định được quy định này tính theo ngày ký, ngày thu tiền hay ngày bàn giao, nên chưa chọn được điều luật áp dụng. Đây là giới hạn hiện tại của hệ thống, không phải lỗi của hợp đồng.",
  },
  DATE: {
    title: "Hợp đồng không ghi ngày cần thiết",
    hint: "Thiếu ngày làm mốc (ví dụ ngày thu tiền) để biết điều luật nào đang có hiệu lực.",
  },
  NO_AI: {
    title: "Chưa chạy AI đánh giá nội dung",
    hint: "Lần chạy này không gọi AI (hoặc đã hết lượt gọi), nên các điểm kiểm tra còn “chưa xác định”. Bật AI rồi chạy lại.",
  },
  AI_FAILED: {
    title: "Không gọi được AI",
    hint: "Dịch vụ AI báo lỗi trong lần chạy này nên AI chưa đọc các quy định này. Khắc phục kết nối rồi chạy lại.",
  },
  NEEDS_REVIEWER: {
    title: "Cần luật sư xác minh dữ kiện",
    hint: "Các điểm kiểm tra này chỉ kết luận được khi có dữ kiện đã xác minh (điều kiện phát sinh, điều khoản bị cấm, việc thực hiện hợp đồng). AI không thể tự kết luận ở đây nên hệ thống không gọi AI, tránh tốn phí.",
  },
  OUTSIDE_SCOPE: {
    title: "Ngoài phạm vi rà soát dự thảo",
    hint: "Các quy định này cần giấy tờ về việc thực hiện hợp đồng (đã ký, thu tiền, bàn giao…) nên không được đánh giá khi rà soát dự thảo, và không được coi là đã đáp ứng.",
  },
  NOT_TRIGGERED: {
    title: "Không phát sinh nghĩa vụ",
    hint: "Sau khi xét điều kiện riêng, không còn điểm kiểm tra bắt buộc nào áp dụng cho hợp đồng này.",
  },
  AI_PENDING: {
    title: "AI đã đọc nhưng chưa kết luận được",
    hint: "AI đã đọc các đoạn hợp đồng liên quan nhưng chưa kết luận được, hoặc kết luận cần một dữ kiện chưa được xác minh. Lý do ghi ở từng quy định; luật sư có thể xác nhận ở mục Rà soát.",
  },
  NO_EVIDENCE: {
    title: "Không tìm thấy đoạn hợp đồng liên quan",
    hint: "Bước tìm bằng chứng chưa chọn được đoạn nào trong hợp đồng cho quy định này.",
  },
  DONE: { title: "Đã đánh giá", hint: "" },
  OTHER: { title: "Lý do khác", hint: "Xem chi tiết kỹ thuật trong từng quy định." },
};

export type Explanation = { cause: Cause; text: string; fields?: string[] };

/** 2024-08-01 → 01/08/2024 */
export function viDate(iso: string | null | undefined): string {
  const m = iso?.match(/^(\d{4})-(\d{2})-(\d{2})/);
  return m ? `${m[3]}/${m[2]}/${m[1]}` : (iso ?? "");
}

function markerName(code: string | null | undefined): string {
  return code ? label("markerType", code).text.toLowerCase() : "";
}

// "field=None vs EQ …" and "any(field)=[None, None] vs ANY […]" both mean the contract lacks it.
const MISSING_FIELD = /\b(?:any\()?([a-z][a-z_]+)\)?=\[?None\b/g;

function missingFields(reason: string): string[] {
  return [...new Set([...reason.matchAll(MISSING_FIELD)].map((m) => m[1] ?? ""))].filter(Boolean);
}

// Missing contract facts as the question the contract leaves open (field names read as labels).
const OPEN_QUESTIONS: Record<string, string> = {
  la_nha_o_xa_hoi: "căn hộ có phải nhà ở xã hội không",
  la_nha_xay_moi: "căn hộ có phải nhà xây mới không",
  la_giao_dich_dien_tu: "hợp đồng có được giao kết bằng phương thức điện tử không",
  la_hop_dong_theo_mau: "có dùng hợp đồng theo mẫu không",
  co_thoa_thuan_trong_tai: "có thỏa thuận trọng tài không",
  co_thoa_thuan_dat_coc: "có thỏa thuận đặt cọc không",
  ben_ban_co_von_nuoc_ngoai: "bên bán có vốn nước ngoài không",
  tinh_trang_tai_san: "nhà có sẵn hay hình thành trong tương lai",
  future_sale_eligible_before_20240801: "dự án đã đủ điều kiện bán trước 01/08/2024 chưa",
  housing_social_process_before_20240801: "nhà ở xã hội đã triển khai trước 01/08/2024 chưa",
};

export const openQuestion = (field: string) =>
  OPEN_QUESTIONS[field] ?? fieldLabel(field).replace(/^./, (c) => c.toLowerCase());

const notStated = (fields: string[]) => `Còn thiếu thông tin: ${fields.map(openQuestion).join("; ")}.`;

function reasonParts(a: ApplicableRequirement) {
  const reason = (a.reason ?? {}) as Record<string, unknown>;
  return {
    scope: typeof reason.scope === "string" ? reason.scope : "",
    version: typeof reason.version === "string" ? reason.version : "",
  };
}

/** Why a requirement does / does not / may apply to this contract. */
export function explainApplicable(a: ApplicableRequirement): Explanation {
  const { scope, version } = reasonParts(a);
  if (a.applicability_status === "CONFIRMED") {
    return {
      cause: "APPLIES",
      text:
        a.loai_moc && a.moc_ap_dung
          ? `Áp dụng: điều luật đang có hiệu lực tại ngày ${markerName(a.loai_moc)} ${viDate(a.moc_ap_dung)}.`
          : "Áp dụng cho hợp đồng này.",
    };
  }
  if (a.applicability_status === "NOT_APPLICABLE") {
    if (a.scope_status === "NO_MATCH")
      return { cause: "NOT_APPLICABLE", text: "Không dành cho loại hợp đồng hoặc giao dịch này." };
    const later = version.match(/introduced on (\d{4}-\d{2}-\d{2}), after (\d{4}-\d{2}-\d{2})/);
    if (later)
      return {
        cause: "NOT_APPLICABLE",
        text: `Quy định này có hiệu lực từ ${viDate(later[1])}, sau ngày ${markerName(a.loai_moc) || "làm mốc"} ${viDate(later[2])} của hợp đồng, nên không áp dụng.`,
      };
    return { cause: "NOT_APPLICABLE", text: "Không áp dụng cho hợp đồng này." };
  }
  if (a.scope_status === "UNKNOWN") {
    const fields = missingFields(scope).filter((f) => f !== "loai_chu_the");
    if (/party capacity not confirmed/i.test(scope)) {
      // scope_resolver.py writes "party capacity not confirmed by field='CO', other=None": the
      // checks of the team policy with their observed values. None is what the contract lacks.
      const checks = [...(scope.match(/party capacity not confirmed by ([^;]*)/)?.[1] ?? "").matchAll(
        /([\w.]+)=('[^']*'|None)/g,
      )].map((m) => ({ field: (m[1] ?? "").replace(/^\w+\./, ""), missing: m[2] === "None" }));
      const lacking = [...new Set([...checks.filter((c) => c.missing).map((c) => c.field), ...fields])];
      return {
        cause: "PARTY",
        text: lacking.length
          ? notStated(lacking)
          : "Chưa đủ thông tin về các bên và loại giao dịch để biết quy định này có áp dụng không.",
        fields: lacking,
      };
    }
    if (fields.length) {
      const notExtracted = /profile has no field/i.test(scope)
        ? " Hệ thống hiện chưa đọc loại thông tin này từ hợp đồng."
        : "";
      return {
        cause: "MISSING_FACT",
        text: `${notStated(fields)}${notExtracted}`,
        fields,
      };
    }
    return { cause: "OTHER", text: "Chưa xác định được quy định này có dành cho hợp đồng này không." };
  }
  if (a.version_status === "UNKNOWN") {
    if (/marker type unverified/i.test(version))
      return {
        cause: "MARKER",
        text: "Chưa xác định được quy định này tính theo ngày nào, nên chưa chọn được điều luật áp dụng.",
      };
    // catalog_policy.py: the contract was signed after the 2023 laws took effect, and an older
    // project may stay under the old ones.
    const transition = version.match(/transition fact required: transition\.(\w+)/)?.[1];
    if (transition)
      return { cause: "MISSING_FACT", text: notStated([transition]), fields: [transition] };
    if (version.includes("eligible stock: separate case review"))
      return {
        cause: "NEEDS_REVIEWER",
        text: "Dự án đủ điều kiện bán trước 01/08/2024 nên luật sư cần xác định theo luật cũ hay luật mới.",
      };
    const date = version.match(/\b([A-Z_]+) date unknown/);
    if (date)
      return {
        cause: "DATE",
        text: `Thiếu ngày ${markerName(date[1])} nên chưa biết điều luật nào đang có hiệu lực.`,
      };
  }
  return { cause: "OTHER", text: "Chưa xác nhận được quy định này có áp dụng hay không." };
}

const AI_NOT_CALLED = "NO_LLM_CALL";
// The AI read the clause and left no usable reason: say what happens next, not only that it failed.
const NOT_CONCLUDED =
  "AI đã đọc hợp đồng nhưng chưa đủ căn cứ để kết luận; cần luật sư xem điều khoản liên quan.";
// C07 keeps this name when the provider gave no usable answer; its reason says what happened.
const AI_NO_ANSWER = "UNAVAILABLE_PROVIDER_MODEL";

/** The AI service refused or failed: nothing was read, whatever the stored status says. */
export const aiFailed = (c: CriterionResult) =>
  c.model_version === AI_NO_ANSWER && /lỗi API|QUOTA_EXHAUSTED/.test(c.uncertainty_reason ?? "");

function noted(criteria: CriterionResult[], pattern: RegExp) {
  return criteria.some((c) => pattern.test(c.uncertainty_reason ?? ""));
}

/** Criteria with a real finding; the backend's "evaluated" count also includes UNKNOWN ones. */
export function concludedCount(requirement: RequirementResult): number {
  return Math.max(0, requirement.so_tieu_chi_da_danh_gia - requirement.so_unknown);
}

/** One sentence for a requirement row: the result, or the first reason it has none. */
export function explainRequirement(
  requirement: RequirementResult,
  applicable: ApplicableRequirement | undefined,
  criteria: CriterionResult[],
): Explanation {
  const shown = requirementDisplayStatus(requirement);
  if (shown === "OUTSIDE_REVIEW_SCOPE")
    return {
      cause: "OUTSIDE_SCOPE",
      text: "Ngoài phạm vi rà soát dự thảo: cần giấy tờ về việc thực hiện hợp đồng nên chưa đánh giá. Không được coi là đã đáp ứng.",
    };
  if (shown === "NOT_TRIGGERED")
    return {
      cause: "NOT_TRIGGERED",
      text: "Không phát sinh nghĩa vụ: sau khi xét điều kiện riêng, không còn điểm kiểm tra bắt buộc nào áp dụng.",
    };
  if (requirement.status !== "INSUFFICIENT")
    return {
      cause: "DONE",
      // "1/1" says nothing; the count matters only when some checks have no conclusion yet.
      text:
        concludedCount(requirement) === requirement.so_tieu_chi_ap_dung
          ? `${label("requirement", requirement.status).text}.`
          : `${label("requirement", requirement.status).text} (${concludedCount(requirement)}/${requirement.so_tieu_chi_ap_dung} điểm kiểm tra có kết luận).`,
    };
  if (applicable && applicable.applicability_status !== "CONFIRMED") {
    const why = explainApplicable(applicable);
    // An unrecognised scope trace says little; the criteria may name a clearer cause.
    if (why.cause !== "OTHER" || criteria.length === 0) return why;
  }
  if (criteria.length === 0)
    return { cause: "OTHER", text: "Chưa có điểm kiểm tra nào cho quy định này." };
  const read = criteria.find((c) => c.model_version !== AI_NOT_CALLED && !aiFailed(c));
  if (read)
    return {
      cause: "AI_PENDING",
      text: explainCriterion(read) ?? NOT_CONCLUDED,
    };
  if (criteria.some(aiFailed))
    return { cause: "AI_FAILED", text: "Không gọi được AI nên chưa kiểm tra quy định này." };
  if (noted(criteria, /offline/i))
    return { cause: "NO_AI", text: "Chưa chạy AI để đọc và đánh giá nội dung hợp đồng." };
  if (noted(criteria, /giới hạn|CALL_LIMIT/i))
    return { cause: "NO_AI", text: "AI chưa đọc tới quy định này." };
  if (noted(criteria, NOT_CONCLUDABLE))
    return {
      cause: "NEEDS_REVIEWER",
      text: "Cần luật sư xác nhận thông tin trước khi kết luận.",
    };
  if (noted(criteria, /selected FINAL/i))
    return { cause: "NO_EVIDENCE", text: "Không tìm thấy đoạn hợp đồng liên quan để kiểm tra." };
  return { cause: "OTHER", text: "Chưa đủ bằng chứng để kết luận." };
}

// C07 skipped the AI call: no answer could become a finding without a verified fact.
const NOT_CONCLUDABLE = /Không gọi AI: điểm kiểm tra này cần dữ kiện/;

/**
 * Exclusion reasons are engine strings (backend review_scope.py, criterion_reasoner.py,
 * requirement_aggregator.py). Known prefixes become a Vietnamese sentence; null otherwise.
 */
function exclusionSentence(raw: string): string | null {
  if (/^REVIEW_SCOPE_EXCLUDED:/.test(raw))
    return "Ngoài phạm vi rà soát dự thảo: điểm này cần giấy tờ về việc ký kết, thu tiền, bàn giao hoặc hồ sơ bên ngoài nên chưa được đánh giá. Không được coi là đã đáp ứng.";
  if (/^C05 (?:NOT_APPLICABLE|scope exclusion):/.test(raw))
    return "Quy định này không áp dụng cho hợp đồng theo thông tin đọc được (loại giao dịch, các bên hoặc loại nhà ở).";
  if (/^Optional mechanism verified as not selected/.test(raw))
    return "Hợp đồng không chọn cơ chế tùy chọn này nên quy định không áp dụng.";
  return null;
}

/** Short Vietnamese label for a criterion's exclusion reason (the badge tag). */
export function exclusionText(reason: string | null | undefined): string {
  const raw = (reason ?? "").trim();
  if (/^REVIEW_SCOPE_EXCLUDED:/.test(raw)) return "ngoài phạm vi rà soát dự thảo";
  if (/^C05 (?:NOT_APPLICABLE|scope exclusion):/.test(raw)) return "không áp dụng cho hợp đồng này";
  if (/^Optional mechanism verified as not selected/.test(raw)) return "hợp đồng không chọn cơ chế này";
  if (!raw || ENGINE_TRACE.test(raw) || /^[A-Z0-9_]+(?::|$)/.test(raw)) return "không áp dụng";
  return stripEngineMarks(raw);
}

// Sentences written by the engine for engineers, not for readers.
const ENGINE_TRACE =
  /Cannot accept a finding|Unresolved gate|Provider uncertainty|Requirement applicability|Criterion (?:local_applicability|requires)|^(?:INSUFFICIENT|UNKNOWN):|\b[a-z]+_[a-z_]+=/;

// The start of state_form.MESSAGE in the backend.
const STATE_FORM = /Câu này giữ nguyên theo hợp đồng mẫu của Nhà nước/;

/**
 * One Vietnamese sentence for a stored machine explanation (criterion result, review card).
 * Text a person or the AI wrote in Vietnamese is kept; engine traces are translated by their
 * first, most basic cause. The raw text stays available under "chi tiết kỹ thuật".
 */
export function readableReason(text: string | null | undefined): string | null {
  const raw = (text ?? "").trim();
  if (!raw) return null;
  const excluded = exclusionSentence(raw);
  if (excluded) return excluded;
  if (!ENGINE_TRACE.test(raw)) return stripEngineMarks(raw);
  const disagreement = raw.match(/(?:Hai|Các) lần hỏi AI[^;]*/);
  if (disagreement) return disagreement[0].trim();
  if (STATE_FORM.test(raw))
    return `Câu này giữ nguyên theo hợp đồng mẫu của Nhà nước (Mẫu Ia, Nghị định 96/2024/NĐ-CP) nên không kết luận là ${
      raw.includes("là thiếu điều khoản") ? "thiếu điều khoản" : "vi phạm"
    }.`;
  const measured = raw.match(/\[BACKEND_LANGUAGE_CHECK\]\s*([^;]+)/);
  if (measured?.[1]) return measured[1].trim();
  if (/applicability\/scope\/version is not confirmed/i.test(raw))
    return "Chưa kết luận vì chưa xác nhận quy định này áp dụng cho hợp đồng (hợp đồng chưa cho biết đủ thông tin về các bên hoặc loại giao dịch). Lý do cụ thể ghi ở quy định.";
  if (/offline|NO_LLM_CALL/i.test(raw)) return "Chưa chạy AI để đọc nội dung hợp đồng.";
  if (/giới hạn số criterion|CALL_LIMIT/i.test(raw)) return "AI chưa đọc tới điểm này.";
  if (NOT_CONCLUDABLE.test(raw))
    return "Điểm kiểm tra này cần dữ kiện được xác minh trước khi kết luận; luật sư xem xét ở mục Rà soát.";
  if (/selected FINAL/i.test(raw)) return "Không tìm thấy đoạn hợp đồng liên quan để kiểm tra.";
  if (/QUOTA_EXHAUSTED/.test(raw))
    return "Không gọi được AI: tài khoản AI đã hết hạn mức. Cần nạp thêm rồi chạy lại.";
  if (/lỗi API/.test(raw)) return "Không gọi được AI do lỗi kết nối tới nhà cung cấp; chạy lại sau.";
  if (/MODEL_DISAGREEMENT/.test(raw)) return "Các lần hỏi AI cho kết quả khác nhau nên chưa kết luận.";
  if (/TEMPLATE_PLACEHOLDER/.test(raw))
    return "Đoạn hợp đồng liên quan còn chỗ trống chưa điền (bản mẫu), nên chưa kết luận.";
  if (/QUOTE_(?:OFFSET_)?MISMATCH|AMBIGUOUS_QUOTE/.test(raw))
    return "AI đưa trích dẫn không khớp nguyên văn hợp đồng nên kết luận bị loại.";
  // What the contract still lacks, in the AI's own short words; its reasoning stays in the trace.
  const open = raw.match(/Cần làm rõ: ([^;]+)/);
  if (open?.[1]) return `Cần làm rõ: ${stripEngineMarks(open[1].trim())}`;
  const ai = raw.match(/Semantic predicate has not been reviewed( \(AI proposed \w+\))?:\s*([^;]+)/);
  // An AI that did conclude is shown apart as a suggestion; here only why it was not accepted.
  if (ai?.[2] && !ai[1]) {
    // Sentences with engine words ("… kết luận VIOLATED") say nothing to a reader.
    const why = ai[2].trim().split(/(?<=[.!?])\s+(?=\p{Lu})/u).filter((s) => plain(s)).join(" ");
    return why
      ? `AI chưa kết luận được: ${why.replace(/\.?$/, ".")}`
      : NOT_CONCLUDED;
  }
  if (/AI còn liệt kê điều kiện chưa rõ/.test(raw))
    return "AI còn nêu điều kiện chưa rõ nên chưa kết luận.";
  if (/case facts|local_applicability/i.test(raw))
    return "Điểm kiểm tra này chỉ áp dụng khi có điều kiện phát sinh cụ thể; điều kiện đó chưa được xác minh nên kết luận của AI chưa được chấp nhận.";
  if (/^INSUFFICIENT/.test(raw)) return "Chưa kết luận được: các điểm kiểm tra bắt buộc chưa có kết luận.";
  return "Chưa kết luận được vì thiếu thông tin.";
}

export type AiSuggestion = { finding: string; text: string };

/**
 * What the AI proposed for a criterion the backend did not accept (a hint for the reviewer,
 * never a finding). Its quotes, already checked against the contract, are the evidence shown.
 */
export function aiSuggestion(reason: string | null | undefined): AiSuggestion | null {
  const raw = reason ?? "";
  const proposed = raw.match(/\(AI proposed (SATISFIED|VIOLATED|MISSING)\):\s*([^;]+)/);
  if (proposed?.[1] && proposed[2]) return { finding: proposed[1], text: proposed[2].trim() };
  const kept = raw.match(/AI suggestion \(not accepted\): (SATISFIED|VIOLATED|MISSING) \| (.+)$/);
  if (kept?.[1] && kept[2]) return { finding: kept[1], text: stripEngineMarks(kept[2]) };
  return null;
}

/** Short reason under one criterion, instead of the raw module trace. */
export function explainCriterion(c: CriterionResult): string | null {
  // Excluded criteria are not pending a conclusion; their badge says why they do not count.
  if (c.finding !== "UNKNOWN" || c.excluded) return null;
  const reason = c.uncertainty_reason ?? "";
  if (c.model_version === AI_NOT_CALLED && /offline/i.test(reason)) return "Chưa chạy AI.";
  return readableReason(reason) ?? "Chưa kết luận được vì thiếu thông tin.";
}

/**
 * The language rule is checked over the whole contract; its stored quote is only a sample line
 * (often a heading about something else), so it must not be shown as the reason for the result.
 */
export const checksWholeContract = (c: CriterionResult) =>
  (c.model_version ?? "").startsWith("BACKEND_LANGUAGE_CHECK");

/** How many criteria the AI read in this run; the backend's own checks (BACKEND_…) are not AI. */
export function aiUsage(criteria: CriterionResult[]) {
  const called = criteria.filter(
    (c) => !/^(?:NO_LLM|BACKEND_|UNAVAILABLE_)/.test(c.model_version ?? ""),
  ).length;
  const failed = criteria.filter(aiFailed).length;
  // Mostly failed = the contract was not read, so the report has no conclusion to give.
  return { total: criteria.length, called, failed, broken: failed > called };
}

export const SCAN_INCOMPLETE =
  "AI chưa đọc hết hợp đồng trong lần phân tích này, nên một số quy định chưa được xem. Nên phân tích lại.";

/**
 * The whole-contract scan stopped early, or the AI service failed on more than 5% of the checks
 * (wording.py scan_incomplete).
 */
export function scanIncomplete(content: ReportContent): boolean {
  const { failed, called } = aiUsage(content.compliance.criterion_results);
  if (20 * failed > failed + called) return true;
  const notes = (content.audit as { diagnostics?: unknown }).diagnostics;
  return (
    Array.isArray(notes) &&
    notes.some((d) => (d as { step?: unknown } | null)?.step === "FULL_DOCUMENT_REVIEW")
  );
}

/** The AI did not read the clauses: nothing here to rely on, or to send to a lawyer. */
export function notRead(content: ReportContent): boolean {
  const results = content.compliance.requirement_results;
  const { called, broken } = aiUsage(content.compliance.criterion_results);
  const open = ["INSUFFICIENT", "OUTSIDE_REVIEW_SCOPE", "NOT_TRIGGERED"];
  return (
    results.length === 0 ||
    ((broken || called === 0) && results.every((r) => open.includes(requirementDisplayStatus(r))))
  );
}
