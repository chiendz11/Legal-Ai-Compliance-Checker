import { useEffect, useMemo, useRef, useState } from "react";

import type { Chunk } from "../../../shared/api/client";
import { displayText } from "../../../shared/text";
import { scrollInsidePane, type PdfMark, type PdfTarget } from "./PdfViewer";

/** A mark that also knows its exact place in the text the system read. */
export type TextMark = PdfMark & { doanId: string; start?: number };

type Range = { from: number; to: number };
type Line = Range & { className?: string };

const ARTICLE = /^(?:Điều|ĐIỀU)\s+\d+[a-zđ]?\s*[.:]/u;

/** Offsets are used when they hold the quote; otherwise the quote is looked up. */
function rangeOf(text: string, quote: string | undefined, start?: number): Range | null {
  if (!quote) return null;
  if (start !== undefined && text.startsWith(quote, start))
    return { from: start, to: start + quote.length };
  const found = text.indexOf(quote);
  return found < 0 ? null : { from: found, to: found + quote.length };
}

function linesOf(text: string, first: boolean): Line[] {
  const lines: Line[] = [];
  let from = 0;
  let title = first; // the national heading and the contract's name open the document, centred
  for (const line of text.split("\n")) {
    const upper = line === line.toUpperCase() && /\p{Lu}{2}/u.test(line);
    if (title && line.trim() && !upper && !/^(?:Độc lập|Số)\b/u.test(line.trim())) title = false;
    if (line.trim())
      lines.push({
        from,
        to: from + line.length,
        className: title ? "title" : ARTICLE.test(line) ? "article" : undefined,
      });
    from += line.length + 1;
  }
  return lines;
}

/**
 * A Word contract has no fixed pages a browser can draw, so its stored text is shown as a sheet,
 * with the same colours and clicks as the PDF viewer. Marks use the exact character offsets.
 */
export function ContractText({
  chunks,
  target,
  marks,
  onMark,
}: {
  chunks: Chunk[];
  target: PdfTarget | null;
  marks: TextMark[];
  onMark: (id: string) => void;
}) {
  const box = useRef<HTMLDivElement>(null);
  const [hot, setHot] = useState<string | null>(null); // the whole passage is framed, not one line
  const aimed = useMemo(() => {
    if (!target) return null;
    const own = chunks.filter((c) => !target.doanId || c.doan_id === target.doanId);
    for (const chunk of own) {
      const range = rangeOf(chunk.noi_dung, target.quote, target.start);
      if (range) return { doanId: chunk.doan_id, ...range };
    }
    return null;
  }, [chunks, target]);

  useEffect(() => {
    const hit = aimed && box.current?.querySelector<HTMLElement>(".aimed");
    if (hit) scrollInsidePane(hit, target?.picked ? "nearest" : "center");
  }, [aimed, target]);

  return (
    <div className="pdf-scroll">
      <div className="contract-sheet" ref={box}>
        {chunks.map((chunk, i) => {
          // Both keep one character per character, so offsets still hold.
          const text = displayText(chunk.noi_dung);
          const ranges = marks.flatMap((mark) => {
            const range =
              mark.doanId === chunk.doan_id && rangeOf(chunk.noi_dung, mark.quote, mark.start);
            return range ? [{ mark, ...range }] : [];
          });
          const here = aimed?.doanId === chunk.doan_id ? aimed : null;
          const cuts = [...ranges, ...(here ? [here] : [])].flatMap((r) => [r.from, r.to]);
          return linesOf(text, i === 0).map((line) => {
            const points = [
              ...new Set([line.from, line.to, ...cuts.filter((c) => c > line.from && c < line.to)]),
            ].sort((a, b) => a - b);
            return (
              <p key={`${chunk.doan_id}:${line.from}`} className={line.className}>
                {points.slice(0, -1).map((from, n) => {
                  const piece = text.slice(from, points[n + 1]);
                  // The most urgent mark comes last in the list and wins where marks overlap.
                  const mark = ranges.filter((r) => r.from <= from && from < r.to).at(-1)?.mark;
                  const hit = !!here && here.from <= from && from < here.to;
                  if (!mark && !hit) return piece;
                  return (
                    <mark
                      key={from}
                      className={[
                        mark ? `contract-mark tone-${mark.tone}` : "contract-mark",
                        hit && "aimed",
                        mark && hot === mark.id && "hot",
                      ]
                        .filter(Boolean)
                        .join(" ")}
                      onMouseEnter={mark && (() => setHot(mark.id))}
                      onMouseLeave={mark && (() => setHot(null))}
                      onClick={mark && (() => onMark(mark.id))}
                    >
                      {piece}
                    </mark>
                  );
                })}
              </p>
            );
          });
        })}
      </div>
    </div>
  );
}
