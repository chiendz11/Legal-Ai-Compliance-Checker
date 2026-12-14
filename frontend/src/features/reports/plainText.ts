import type { RiskResult } from "../../shared/api/client";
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

/**
 * A long contract is read in batches and each batch leaves its own note ("…; Batch này …; D11 có
 * …"). The first note states the finding. Chunk labels (D16) mean nothing to a reader.
 */
export function readingNotes(text: string | null | undefined): string[] {
  return stripEngineMarks(text ?? "")
    .split(/;\s+/)
    .map((note) =>
      note
        .replace(/\s+(?:tại|ở|trong|theo)\s+D\d+(?!\w)/g, "") // "… tại D16": label and preposition
        .replace(/\bD\d+(?!\w)/g, "một đoạn hợp đồng")
        .replace(/\b(b)atch\b(?: này\b)?/gi, (_, b) => (b === "B" ? "Phần này" : "phần này"))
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

/** The catalogue's description of a risk as stored. */
export function riskDescription(risk: RiskResult): string {
  return (risk.risk_snapshot as { mo_ta?: string } | undefined)?.mo_ta ?? "";
}

/** The first sentence of a risk description says what can go wrong; the rest is engine notes. */
export function consequence(risk: RiskResult): string | null {
  return plain(riskDescription(risk).split(/(?<=\.)\s+/)[0]);
}
