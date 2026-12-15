import { describe, expect, it } from "vitest";

import { type ContractMark, joinMarks, placesOf } from "./contractMarks";

const texts = new Map(
  [
    ["A", "Điều 7. Phạt vi phạm"],
    ["B", "Bên Mua chậm thanh toán chịu lãi phạt 0,03%/ngày."],
    ["C", "Điều 8. Giải quyết tranh chấp"],
    ["D", "Bên Bán chậm bàn giao cũng chịu phạt."],
  ].map(([id, noi_dung], i) => [id!, { noi_dung: noi_dung!, i }]),
);

const piece = (doanId: string, rules: string[]): ContractMark => ({
  id: doanId,
  tone: "reviewer",
  places: [
    [
      {
        page: 1,
        pageEnd: 1,
        doanId,
        start: 0,
        quote: texts.get(doanId)!.noi_dung,
        order: texts.get(doanId)!.i,
      },
    ],
  ],
  checks: rules.map((r) => ({
    key: `${doanId}-${r}`,
    tone: "reviewer",
    title: r,
    note: `Ghi chú ${r}.`,
    requirement: r,
  })),
});

const shape = (marks: ContractMark[]) =>
  marks.map((m) => m.places.map((place) => place.map((p) => p.doanId).join("+")));

describe("joinMarks", () => {
  it("makes a clause and its heading one place", () => {
    expect(shape(joinMarks([piece("A", ["phat"]), piece("B", ["phat", "lai"])], texts))).toEqual([
      ["A+B"],
    ]);
  });

  it("makes places that lead to the same rules one mark, one entry per rule", () => {
    const marks = joinMarks([piece("B", ["phat"]), piece("C", ["tranh_chap"]), piece("D", ["phat"])], texts);
    expect(shape(marks)).toEqual([["B", "D"], ["C"]]);
    expect(marks[0]!.checks).toHaveLength(1);
  });

  it("keeps places with other rules apart, yet lists all places of one rule", () => {
    const marks = joinMarks([piece("B", ["phat"]), piece("D", ["phat", "ban_giao"])], texts);
    expect(shape(marks)).toEqual([["B"], ["D"]]);
    expect(placesOf(marks, "phat").map((p) => p[0]!.doanId)).toEqual(["B", "D"]);
  });
});
