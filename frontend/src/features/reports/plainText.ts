import type { CriterionResult, RiskResult } from "../../shared/api/client";
import { stripEngineMarks } from "../../shared/components/ui";

const VIETNAMESE = /[ăâđêôơưàáạảãèéẹẻẽìíịỉĩòóọỏõùúụủũỳýỵỷỹ]/i;
// Words the engine writes for engineers; a sentence carrying them is not shown to readers.
const ENGINE_WORDS =
  /\b(?:finding|gate|requirement|criterion|VIOLATED|MISSING|UNKNOWN|HIGH|MEDIUM|LOW|quy_tac\w*|TC_[A-Z0-9_]+)\b/;

/** Stored machine text as a reader sentence, or null when it is an engine trace. */
export function plain(text: string | null | undefined): string | null {
  const clean = text ? stripEngineMarks(text) : "";
  return clean && VIETNAMESE.test(clean) && !ENGINE_WORDS.test(clean) ? clean : null;
}

// Working terms the AI copies from its instructions (wording.py keeps the same list).
const WORKING_TERMS: [RegExp, string][] = [
  [/\b(?:document[ _])?fact[ _]?sheet\b/gi, "thông tin trích từ hợp đồng"],
  [/\b(?:document[ _])?risk[ _]signals?\b/gi, "dấu hiệu rủi ro"],
  [/\binterpretation_notes\b/g, "ghi chú áp dụng"],
  [/\bplaceholder\b/gi, "ô trống"],
  [/\bscope\b/gi, "phạm vi"],
  [/\btín hiệu\b/g, "dấu hiệu"],
  [/\bTín hiệu\b/g, "Dấu hiệu"],
  [/\bGCN\b/g, "Giấy chứng nhận"],
  [/\bVND\b/g, "đồng"],
];
// Names of the engine's own risk signals ("PAYMENT_GCN_CONFLICT").
const SIGNAL_CODE = "[A-Z][A-Z0-9]+(?:_[A-Z0-9]+)+";
// "…, phù hợp tín hiệu A_B/C_D và trái giới hạn" → "…, trái giới hạn".
const SIGNAL_ASIDE = new RegExp(
  `,?\\s*(?:phù hợp|khớp)(?: với)?(?: các)? (?:tín hiệu|dấu hiệu)(?: rủi ro)?\\s+${SIGNAL_CODE}` +
    `(?:\\s*[/,]\\s*${SIGNAL_CODE})*(\\s+và(?=\\s))?`,
  "g",
);

/** The reader's word for a working term; the sentence is otherwise unchanged. */
export function plainWords(text: string): string {
  const cleaned = text
    .replace(SIGNAL_ASIDE, (_, and) => (and ? "," : ""))
    .replace(new RegExp(`\\s*\\b${SIGNAL_CODE}\\b`, "g"), "");
  return WORKING_TERMS.reduce((out, [term, word]) => out.replace(term, word), cleaned);
}

const tidy = (note: string) =>
  note
    .replace(/\s+(?:tại|ở|trong|theo)\s+D\d+(?!\w)/g, "") // "… tại D16": label and preposition
    .replace(/\bD\d+(?!\w)/g, "một đoạn hợp đồng")
    .replace(/\b(b)atch\b(?: này\b)?/gi, (_, b) => (b === "B" ? "Phần này" : "phần này"));

/**
 * A long contract is read in batches and each batch leaves its own note ("…; Batch này …; D11 có
 * …"). The first note states the finding. Chunk labels (D16) mean nothing to a reader.
 */
export function readingNotes(text: string | null | undefined): string[] {
  return stripEngineMarks(text ?? "")
    .split(/;\s+/)
    .map((note) =>
      plainWords(tidy(note))
        .trim()
        .replace(/^./, (c) => c.toUpperCase())
        .replace(/[.\s]*$/, "."),
    )
    .filter((note) => note.length > 1);
}

// Sentences about the AI's own inputs (its fact sheet, risk signals), not about the contract.
const ABOUT_INPUTS =
  /fact[ _]?sheet|risk signal|tín hiệu|placeholder|\bC\d\d\b|tiêu chí này|(?:dữ liệu|dữ kiện) (?:được |đã |hiện )?(?:cung cấp|cấp|có)/i;

/** The one or two sentences of a machine explanation that are about the contract itself. */
export function passageNote(text: string | null | undefined): string | null {
  const sentences = readingNotes(text)
    .flatMap((note) => note.split(/(?<=[.!?])\s+(?=\p{Lu})/u))
    .filter((s) => plain(s) && !ABOUT_INPUTS.test(s));
  return sentences.slice(0, 2).join(" ") || null;
}

// A clause in which the AI only reports on its own inputs, or says something else changes nothing.
const ASIDE =
  /fact[ _]?sheet|risk[ _]signal|interpretation_notes|placeholder|(?:ô trống|chỗ trống|tín hiệu|dấu hiệu|rủi ro|mâu thuẫn|dữ kiện)[^.;]*không (?:liên quan|làm (?:thay )?đổi|ảnh hưởng)|không (?:thấy|có) mâu thuẫn|xác nhận điểm này|phù hợp với trích dẫn|^(?:tín hiệu|dấu hiệu)[^.;]*(?:củng cố|hỗ trợ đối chiếu)|^phạm vi (?:áp dụng|tiêu dùng)[^,;]*(?:phù hợp|khớp)$/i;
// The AI's words for the rule it was given; a reader knows it as the rule.
const RULE_WORDS: [RegExp, string][] = [
  [/(?<!\p{L})mệnh đề(?!\p{L})/gu, "nội dung"],
  [/(?<!\p{L})Mệnh đề(?!\p{L})/gu, "Nội dung"],
  [/(?<!\p{L})tiêu chí(?!\p{L})/gu, "quy định"],
  [/(?<!\p{L})Tiêu chí(?!\p{L})/gu, "Quy định"],
];

// The AI ends the explanation of a violated check with one sentence on how to fix the clause;
// a contract read in parts joins its notes with ".; ".
const FIX = /\s*Gợi ý sửa:\s*([\s\S]*?)(?=\.;\s|;\s+(?:Batch|Chunk|Các chunk)(?!\p{L})|$)/u;

/** How the AI proposes to fix the clause, apart from what it found (wording.py reader_fix). */
export function readerFix(text: string | null | undefined): string | null {
  const found = FIX.exec(stripEngineMarks(text ?? ""));
  const fix = found ? plainWords(tidy(found[1]!)).trim().replace(/\.+$/, "") : "";
  return plain(fix) ? `${fix.replace(/^./, (c) => c.toUpperCase())}.` : null;
}

/**
 * What the contract says about one check, for a reader who is not a lawyer: the explanation the
 * AI stored, without the clauses about its own inputs and without its working terms. A contract
 * read in parts leaves one note per part, joined by ".; "; the first one states the finding.
 * Null when nothing readable is left (summary.py reader_note does the same for the files).
 */
export function readerNote(text: string | null | undefined): string | null {
  const note = stripEngineMarks(text ?? "")
    .replace(FIX, "")
    .split(/\.;\s+|;\s+(?=(?:Batch|Chunk|Các chunk)\b)/)
    .find((part) => plain(part));
  if (!note) return null;
  const said = tidy(note)
    .replace(/\s*theo interpretation_notes\b/gi, "")
    .replace(SIGNAL_ASIDE, (_, and) => (and ? "," : ""));
  const sentences: string[] = [];
  for (const sentence of said.split(/(?<=[.!?])\s+(?=\p{Lu})/u)) {
    const kept: string[] = [];
    let dropped = false;
    for (const clause of sentence.replace(/[.\s]+$/, "").split(/;\s+/)) {
      // A short clause after a dropped one has lost its subject ("…; thiết bị theo nhà sản xuất").
      const orphan = dropped && /^\p{Ll}/u.test(clause) && clause.split(/\s+/).length <= 6;
      if (ASIDE.test(clause) || orphan) dropped = true;
      else {
        dropped = false;
        kept.push(clause);
      }
    }
    const text = RULE_WORDS.reduce((out, [term, word]) => out.replace(term, word), plainWords(kept.join("; ")));
    // The sentence it answered ("Tuy nhiên, …") may have been one about the AI's inputs.
    const opening = sentences.length ? text : text.replace(/^Tuy nhiên,\s*/, "");
    if (plain(opening)) sentences.push(`${opening.trim().replace(/^./, (c) => c.toUpperCase())}.`);
  }
  return sentences.slice(0, 3).join(" ") || null;
}

export type ReaderQuote = { doanId: string; start: number; end: number; text: string };

const tokens = (text: string) =>
  new Set(text.toLowerCase().match(/[\p{L}\p{N}%]{3,}|\d+%?/gu) ?? []);

/** Checks of one point often quote the same clause: it is shown once, in its longest form. */
export function distinctQuotes(lists: ReaderQuote[][]): ReaderQuote[][] {
  const out = lists.map(() => [] as ReaderQuote[]);
  const seen: [owner: number, at: number][] = [];
  lists.forEach((list, owner) =>
    list.forEach((quote) => {
      const same = seen.find(([o, at]) => {
        const text = out[o]![at]!.text;
        return text.includes(quote.text) || quote.text.includes(text);
      });
      if (!same) seen.push([owner, out[owner]!.push(quote) - 1]);
      else if (quote.text.length > out[same[0]]![same[1]]!.text.length)
        out[same[0]]![same[1]] = quote;
    }),
  );
  return out;
}

/**
 * The passages to show under an explanation. The AI quotes line by line, so lines that follow
 * each other in one passage are one quote; the quotes the explanation talks about come first, and
 * a contract read in parts often carries quotes of parts that found nothing, which are left out.
 */
export function readerQuotes(
  evidence: CriterionResult["evidence"],
  note: string | null,
  limit = 2,
): ReaderQuote[] {
  const quotes: ReaderQuote[] = [];
  for (const e of evidence ?? []) {
    const text = e.trich_dan.replace(/\s+/g, " ").trim();
    const last = quotes[quotes.length - 1];
    const gap = last && last.doanId === e.doan_id ? e.ky_tu_bat_dau - last.end : -1;
    if (last && gap >= 0 && gap <= 8) {
      last.end = e.ky_tu_ket_thuc;
      last.text = `${last.text} ${text}`;
    } else quotes.push({ doanId: e.doan_id, start: e.ky_tu_bat_dau, end: e.ky_tu_ket_thuc, text });
  }
  const said = tokens(note ?? "");
  const scored = quotes.map((quote, order) => ({
    quote,
    order,
    score: [...tokens(quote.text)].filter((word) => said.has(word)).length,
  }));
  const best = Math.max(0, ...scored.map((row) => row.score));
  const relevant = scored.filter((row) => row.score >= Math.max(2, best / 2));
  return (relevant.length ? relevant : scored)
    .sort((a, b) => b.score - a.score || a.order - b.order)
    .slice(0, limit)
    .sort((a, b) => a.order - b.order)
    .map((row) => row.quote);
}

/** The catalogue's description of a risk as stored. */
export function riskDescription(risk: RiskResult): string {
  return (risk.risk_snapshot as { mo_ta?: string } | undefined)?.mo_ta ?? "";
}

/** The first sentence of a risk description says what can go wrong; the rest is engine notes. */
export function consequence(risk: RiskResult): string | null {
  return plain(riskDescription(risk).split(/(?<=\.)\s+/)[0]);
}
