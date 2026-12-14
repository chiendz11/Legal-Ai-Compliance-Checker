import type { LegalBasisItem, LegalSourceDetail } from "../../shared/api/client";
import { viDate } from "./explain";

export const VALIDITY_BASIS: Record<string, string> = {
  CONTRACT_DATE: "Ngày hợp đồng",
  ASSESSMENT_DATE: "Ngày đánh giá",
};

/**
 * vbpl.vn moved to a new site. Old document pages (".../Pages/vbpq-thuoctinh.aspx?ItemID=N",
 * "vbpq-toanvan.aspx") open the same document at "/van-ban/chi-tiet/van-ban--N"; the API does
 * this for legal-basis items and this mirrors it for links read straight from the report.
 * Other retired vbpl.vn pages (e.g. "related documents", which names another document) have
 * no safe equivalent and become a search for the document number and name.
 */
const OLD_VBPL_DOC =
  /^https?:\/\/(?:www\.)?vbpl\.vn\/.+\/Pages\/vbpq-(?:thuoctinh|toanvan)\.aspx\?(?:.*&)?ItemID=(\d+)/i;
const DEAD_SOURCE = /vbpl\.vn\/.+\/Pages\//i;

export function legalSourceUrl(url: string | null | undefined, query: string): string | null {
  const moved = url?.match(OLD_VBPL_DOC);
  if (moved) return `https://vbpl.vn/van-ban/chi-tiet/van-ban--${moved[1]}`;
  if (url && !DEAD_SOURCE.test(url)) return url;
  const text = query.trim();
  return text ? `https://www.google.com/search?q=${encodeURIComponent(text)}` : null;
}

/** Short validity mark for a chip; null when the law was in force on both dates. */
export function validityTag(item: LegalBasisItem): string | null {
  const on = (basis: string) => item.validity?.find((v) => v.basis === basis)?.state;
  const [signed, now] = [on("CONTRACT_DATE"), on("ASSESSMENT_DATE")];
  if (signed === "EXPIRED") return "đã hết hiệu lực vào ngày hợp đồng";
  if (signed === "NOT_YET") return "chưa có hiệu lực vào ngày hợp đồng";
  if (now === "EXPIRED") return "nay đã hết hiệu lực";
  if (signed === "UNKNOWN" || now === "UNKNOWN") return "chưa rõ ngày hết hiệu lực";
  return null;
}

/** "Điều 17, Luật Kinh doanh bất động sản số 29/2023/QH15 (hiệu lực từ 01/08/2024)". */
export function citationText(source: LegalSourceDetail): string {
  const doc = source.document;
  if (!doc) return source.title;
  const law = [doc.ten_van_ban, doc.so_hieu && `số ${doc.so_hieu}`].filter(Boolean).join(" ");
  const range = doc.effective_from
    ? ` (hiệu lực từ ${viDate(doc.effective_from)}${doc.effective_to ? `, hết hiệu lực từ ${viDate(doc.effective_to)}` : ""})`
    : "";
  return `${source.kind === "ARTICLE" ? `${source.title}, ` : ""}${law}${range}`;
}

const PAGE_HEADER = /^CÔNG BÁO\s*\/\s*Số\s/;
const PAGE_NUMBER = /^\d{1,4}$/;
// A new clause, point, dash item or article heading starts its own paragraph. "Điều 17" without
// the dot is a reference inside a sentence that happened to wrap there.
const STARTS_PARAGRAPH =
  /^(?:["“]?\d{1,3}[a-zđ]?\s*[.)]\s|["“]?[a-zđ]\d?\s*\)|[-–+•*]\s|["“]?Điều \d+[a-zđ]?\.|(?:Mục|Chương|Phần)\s+[\dIVXLC]+\.?$)/u;
const ENDS_PARAGRAPH = /[.;:!?”"…]$/u;
const NEXT_HEADING = /^(?:Mục|Chương|Phần)\s+[\dIVXLC]+\.?$/iu;

/**
 * Stored law text keeps the line breaks of the printed page. Lines of one sentence are joined
 * again, and what the page added (gazette header, page number, the heading of the next part) is
 * left out. Words are never changed.
 */
export function lawParagraphs(text: string): string[] {
  const raw = text.replace(/\r/g, "").split("\n").map((l) => l.replace(/\s+/g, " ").trim());
  const lines = raw.filter((line, i) => {
    if (PAGE_HEADER.test(line)) return false;
    if (!PAGE_NUMBER.test(line)) return true;
    // A number right above text is a footnote mark; a page number stands alone.
    return ![raw[i - 1], raw[i + 1]].every((l) => !l || PAGE_HEADER.test(l));
  });
  const out: string[] = [];
  let open = false; // the last paragraph may continue on the next line
  for (const line of lines) {
    if (!line) continue;
    const last = out.at(-1);
    // A page break leaves blank lines inside a sentence; only its end closes the paragraph.
    if (last !== undefined && open && !STARTS_PARAGRAPH.test(line) && !isHeading(line, last))
      out[out.length - 1] = `${last} ${line}`;
    else out.push(line);
    open = !ENDS_PARAGRAPH.test(line);
  }
  // "Mục 2 / NHÀ Ở THUỘC TÀI SẢN CÔNG" after the last clause belongs to the next article.
  let end = out.length;
  while (end > 1 && isUpper(out[end - 1] ?? "")) end -= 1;
  return end > 1 && NEXT_HEADING.test(out[end - 1] ?? "") ? out.slice(0, end - 1) : out;
}

/** A title line; short codes such as "QH15" inside a sentence do not count. */
const isUpper = (line: string) =>
  line === line.toUpperCase() && (line.match(/\p{L}/gu)?.length ?? 0) >= 6;

/** Upper-case titles and an article's own first line stay apart from the text under them. */
function isHeading(line: string, last: string): boolean {
  return isUpper(line) !== isUpper(last) || (/^Điều \d+\w?\. /u.test(last) && /^\p{Lu}/u.test(line));
}
