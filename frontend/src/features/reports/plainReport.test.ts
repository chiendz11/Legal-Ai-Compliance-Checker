import { describe, expect, it } from "vitest";

import { visibleIntakeQuestions } from "../review/PortalPanels";
import { type Bucket, type BucketRow, bucketRows } from "./buckets";
import type { ReportIndex } from "./reportIndex";
import { explainApplicable, readableReason, scanIncomplete } from "./explain";
import { distinctQuotes, readerFix, readerNote, readerQuotes } from "./plainText";
import { withoutRepeat } from "./recommendation";
import { sameReason } from "./ResultMap";

const row = (id: string, bucket: Bucket, reason: string) =>
  ({ requirement: { yeu_cau_ca_id: id }, bucket, reason, fields: [] }) as unknown as BucketRow;

describe("the report says each thing once", () => {
  it("writes a shared reason once, results first", () => {
    const groups = sameReason([
      row("A", "system", "Chưa kiểm tra."),
      row("B", "reviewer", "AI chưa kết luận."),
      row("C", "ok", "Đạt (1/1)."),
      row("D", "reviewer", "AI chưa kết luận."),
      row("E", "ok", "Đạt (2/2)."),
      row("F", "reviewer", "Lý do khác."),
    ]);
    expect(groups.map((g) => g.map((r) => r.requirement.yeu_cau_ca_id))).toEqual([
      ["C", "E"],
      ["B", "D"],
      ["F"],
      ["A"],
    ]);
  });

  it("does not copy the request into the action", () => {
    const asked = ["Hợp đồng phải ghi rõ số tài khoản."];
    const lead = "Bổ sung vào hợp đồng điều khoản thể hiện đúng yêu cầu";
    expect(withoutRepeat(`${lead}: Hợp đồng phải ghi rõ số tài khoản.`, asked)).toBe(`${lead} trên.`);
    const other = `${lead}: Ghi ngày bàn giao.`;
    expect(withoutRepeat(other, asked)).toBe(other);
  });
});

it("shows what the contract still lacks instead of the AI's reasoning", () => {
  const raw =
    "Cannot accept a finding: Provider uncertainty: [MACHINE_DRAFT_REVIEW] Semantic predicate has " +
    "not been reviewed: Giá đã ghi ở phụ lục.; Cần làm rõ: Chưa điền số tiền thuế giá trị gia " +
    "tăng.; Unresolved gate: evidence_validated";
  expect(readableReason(raw)).toBe("Cần làm rõ: Chưa điền số tiền thuế giá trị gia tăng.");
});

it("names the one fact that decides which law governs an older project", () => {
  const why = explainApplicable({
    applicability_status: "UNKNOWN",
    scope_status: "MATCH",
    version_status: "UNKNOWN",
    reason: {
      version:
        "transition fact required: transition.future_sale_eligible_before_20240801 (Article 83(5))",
    },
  } as unknown as Parameters<typeof explainApplicable>[0]);
  expect(why.text).toBe("Còn thiếu thông tin: dự án đã đủ điều kiện bán trước 01/08/2024 chưa.");
});

describe("what a reader who is not a lawyer sees", () => {
  it("keeps the finding and drops what the AI says about its own inputs", () => {
    expect(
      readerNote(
        "[MACHINE_DRAFT_REVIEW] Fact sheet khớp thời hạn 60 tháng và mốc hoàn thành, nghiệm thu; " +
          "thiết bị theo nhà sản xuất. Tuy nhiên, điều khoản cho phép từ chối bảo hành chỉ vì báo " +
          "sau 7 ngày là tín hiệu rủi ro loại trừ trách nhiệm; ô trống về dịch vụ không liên quan, " +
          "không thấy mâu thuẫn khác.",
      ),
    ).toBe(
      "Điều khoản cho phép từ chối bảo hành chỉ vì báo sau 7 ngày là dấu hiệu rủi ro loại trừ trách nhiệm.",
    );
    expect(
      readerNote(
        "Lịch buộc trả 5% cuối trước khi nhận GCN, phù hợp tín hiệu PAYMENT_GCN_CONFLICT/" +
          "PRE_GCN_FULL_PAYMENT_CONDITION và trái giới hạn bắt buộc. Ô trống khác, dữ kiện fact " +
          "sheet và rủi ro ngoài tiêu chí không làm thay đổi kết luận.",
      ),
    ).toBe("Lịch buộc trả 5% cuối trước khi nhận Giấy chứng nhận, trái giới hạn bắt buộc.");
  });

  it("reads the first part's note of a contract read in parts", () => {
    expect(readerNote("Chưa nêu thời hạn hợp đồng.; Batch này không nêu thời hạn.")).toBe(
      "Chưa nêu thời hạn hợp đồng.",
    );
    expect(readerNote("Criterion requires fact X=None")).toBeNull();
  });

  it("joins the lines of one sentence and shows the quotes the note is about", () => {
    const span = (doan_id: string, start: number, end: number, trich_dan: string) =>
      ({ doan_id, ky_tu_bat_dau: start, ky_tu_ket_thuc: end, trich_dan }) as never;
    const quotes = readerQuotes(
      [
        span("D3", 0, 30, "Đã thi công hoàn tất phần móng"),
        span("D14", 10, 49, "Nhận Giấy chứng nhận sau khi đã thanh"),
        span("D14", 50, 85, "toán đủ 100% tiền mua Căn hộ"),
      ],
      "Điều 6 gắn việc nhận Giấy chứng nhận với thanh toán đủ 100%.",
    );
    expect(quotes).toEqual([
      {
        doanId: "D14",
        start: 10,
        end: 85,
        text: "Nhận Giấy chứng nhận sau khi đã thanh toán đủ 100% tiền mua Căn hộ",
      },
    ]);
  });
});

it("shows a clause once per point, in its longest form", () => {
  const quote = (text: string) => ({ doanId: "D14", start: 0, end: text.length, text });
  const [short, whole, other] = ["Nhận Giấy chứng nhận sau khi", "Nhận Giấy chứng nhận sau khi đủ 100%", "Phạt 20% giá bán"].map(quote);
  expect(distinctQuotes([[short!], [other!], [whole!]])).toEqual([[whole], [other], []]);
});

it("reads the AI's fix apart from what it found", () => {
  const text =
    "[MACHINE_DRAFT_REVIEW] Điểm đ khoản 1 Điều 6 buộc Bên Mua trả đủ 100% mới được nhận GCN, " +
    "trái giới hạn bắt buộc. Gợi ý sửa: sửa điểm đ khoản 1 Điều 6 để Bên Mua chỉ trả 5% cuối " +
    "khi đã được cấp GCN.; Batch này không có điều khoản liên quan.";
  expect(readerFix(text)).toBe(
    "Sửa điểm đ khoản 1 Điều 6 để Bên Mua chỉ trả 5% cuối khi đã được cấp Giấy chứng nhận.",
  );
  expect(readerNote(text)).toBe(
    "Điểm đ khoản 1 Điều 6 buộc Bên Mua trả đủ 100% mới được nhận Giấy chứng nhận, trái giới hạn bắt buộc.",
  );
  expect(readerFix("Điều 6 trái giới hạn bắt buộc.")).toBeNull();
});

it("knows when the whole-contract scan did not finish", () => {
  const report = (diagnostics: unknown[], criterion_results: unknown[] = []) =>
    ({ audit: { diagnostics }, compliance: { criterion_results } }) as unknown as Parameters<
      typeof scanIncomplete
    >[0];
  const failed = {
    model_version: "UNAVAILABLE_PROVIDER_MODEL",
    uncertainty_reason: "Không phân tích được criterion: lỗi API QUOTA_EXHAUSTED.",
  };
  const read = Array(40).fill({ model_version: "gpt" });
  expect(scanIncomplete(report([], [failed, ...read]))).toBe(false);
  expect(scanIncomplete(report([], [failed, failed, failed, ...read]))).toBe(true);
  expect(scanIncomplete(report([{ module: "C07", code: "DOCUMENT_RISK_SCAN_COMPLETED" }]))).toBe(false);
  expect(
    scanIncomplete(
      report([{ module: "C07", code: "INVALID_RESPONSE_JSON", step: "FULL_DOCUMENT_REVIEW" }]),
    ),
  ).toBe(true);
});

describe("B2C dynamic intake and client open grouping", () => {
  it("hides intake questions already extracted by C02", () => {
    expect(
      visibleIntakeQuestions({
        muc_dich_giao_dich: "TIEU_DUNG_KHONG_THUONG_MAI",
        ben_ban_la_chu_dau_tu: true,
        la_nha_xay_moi: true,
        tinh_trang_tai_san: null,
      } as never),
    ).toEqual({
      askPurpose: false,
      askSellerType: false,
      askAssetStatus: true,
    });
    expect(visibleIntakeQuestions({} as never)).toEqual({
      askPurpose: true,
      askSellerType: true,
      askAssetStatus: true,
    });
  });

  it("collapses unresolved buckets into a single open group for client view", () => {
    const req = (id: string, status: string) => ({
      yeu_cau_ca_id: id,
      tuan_thu_id: `TT_${id}`,
      status,
      requirement_snapshot_json: {},
    });
    const content = {
      compliance: {
        requirement_results: [
          req("R_OK", "COMPLIANT"),
          req("R_UNK_1", "INSUFFICIENT"),
          req("R_UNK_2", "INSUFFICIENT"),
        ],
        criterion_results: [],
      },
      risks: { compliance: [], citation: [], verification: [] },
      citation_validation: { findings: [] },
      recommendations: { items: [] },
      applicable_legal_scope: [],
    } as unknown as Parameters<typeof bucketRows>[0];
    const index = {
      applicableById: new Map(),
      criteriaByRequirement: new Map(),
      risksByFinding: new Map(),
      findingById: new Map(),
      requirementById: new Map(),
    } as unknown as ReportIndex;
    const clientBuckets = bucketRows(content, index, true).map((r) => r.bucket);
    expect(clientBuckets).toEqual(["ok", "open", "open"]);
  });
});
