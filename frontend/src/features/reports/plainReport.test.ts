import { describe, expect, it } from "vitest";

import type { Bucket, BucketRow } from "./buckets";
import { explainApplicable } from "./explain";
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
