import { describe, expect, it } from "vitest";

import type { ReportContent } from "../../shared/api/client";
import { attentionOf, countPassages } from "./attention";
import { buildIndex } from "./reportIndex";
import { reviewedContent } from "./reviewed";

const content = (effective?: object) =>
  ({
    compliance: {
      requirement_results: [
        { tuan_thu_id: "R_A", yeu_cau_ca_id: "A", status: "NON_COMPLIANT", requirement_snapshot_json: {} },
        { tuan_thu_id: "R_B", yeu_cau_ca_id: "B", status: "INSUFFICIENT", requirement_snapshot_json: {} },
      ],
      criterion_results: [
        { ket_qua_id: "C_A", yeu_cau_ca_id: "A", finding: "VIOLATED", giai_thich: "Máy viết." },
        { ket_qua_id: "C_B", yeu_cau_ca_id: "B", finding: "MISSING", giai_thich: "Máy viết." },
      ],
    },
    citation_validation: { citations: [], findings: [{ finding_id: "F", status: "INVALID" }] },
    contract_profile: { evidence: [] },
    applicable_legal_scope: [],
    recommendations: [],
    risks: {
      compliance: [
        { ket_qua_rui_ro_id: "K_A", source: { ket_qua_tieu_chi_id: "C_A" } },
        { ket_qua_rui_ro_id: "K_B", source: { ket_qua_tieu_chi_id: "C_B" } },
      ],
      citation: [{ ket_qua_rui_ro_id: "K_F", source: { citation_finding_id: "F" } }],
      verification: [],
    },
    audit: effective ? { review: { effective } } : {},
  }) as unknown as ReportContent;

const points = (effective?: object) => {
  const shown = reviewedContent(content(effective));
  return attentionOf(shown, buildIndex(shown)).total;
};

describe("reviewedContent", () => {
  it("leaves a report without edits as it is", () => {
    const stored = content();
    expect(reviewedContent(stored)).toBe(stored);
    expect(points()).toBe(3);
  });

  it("follows the lawyer's status and drops the risks it overturns", () => {
    expect(points({ ket_qua_tuan_thu: { R_A: { status: "COMPLIANT" } } })).toBe(2);
    expect(points({ ket_qua_tieu_chi: { C_B: { finding: "SATISFIED" } } })).toBe(2);
    expect(points({ phat_hien_vien_dan: { F: { status: "VALID" } } })).toBe(2);
  });

  it("shows the lawyer's words and keeps the stored report unchanged", () => {
    const stored = content({ ket_qua_tieu_chi: { C_A: { giai_thich: "Luật sư viết." } } });
    expect(reviewedContent(stored).compliance.criterion_results[0]!.giai_thich).toBe("Luật sư viết.");
    expect(stored.compliance.criterion_results[0]!.giai_thich).toBe("Máy viết.");
    expect(points({ ket_qua_tieu_chi: { C_A: { giai_thich: "Luật sư viết." } } })).toBe(3);
  });
});

describe("countPassages", () => {
  const at = (doanId: string, start: number, end: number) => ({ doanId, start, end });

  it("counts a shared sentence once and a missing clause as one more", () => {
    expect(countPassages([[at("D1", 0, 50)], [at("D1", 20, 80), at("D2", 0, 9)], []])).toBe(3);
  });

  it("keeps passages apart when one broad point quotes both", () => {
    const [a, b] = [at("D1", 0, 10), at("D1", 30, 40)];
    expect(countPassages([[a, b], [a], [b]])).toBe(2);
  });
});
