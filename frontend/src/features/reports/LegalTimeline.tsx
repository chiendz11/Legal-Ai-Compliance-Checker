import type { LegalSourceDetail } from "../../shared/api/client";
import { viDate } from "./explain";
import { VALIDITY_BASIS } from "./lawText";

type Document = NonNullable<LegalSourceDetail["document"]>;
type Relation = LegalSourceDetail["relations"][number];

/** What the other document did to this one, or this one to it. */
const RELATION: Record<string, { INCOMING: string; OUTGOING: string }> = {
  THAY_THE: { INCOMING: "thay thế văn bản này", OUTGOING: "bị văn bản này thay thế" },
  THAY_DANH_MUC_THEO_ND146: {
    INCOMING: "thay danh mục của văn bản này",
    OUTGOING: "có danh mục bị văn bản này thay",
  },
  SUA_DOI_MOT_PHAN: {
    INCOMING: "sửa đổi một phần văn bản này",
    OUTGOING: "được văn bản này sửa đổi một phần",
  },
  PHU_LUC_CUA: { INCOMING: "là phụ lục của văn bản này", OUTGOING: "văn bản chứa phụ lục này" },
  SUA_DOI_NGAY_HIEU_LUC: {
    INCOMING: "sửa ngày hiệu lực của văn bản này",
    OUTGOING: "được văn bản này sửa ngày hiệu lực",
  },
};

const day = (iso: string) => Date.parse(`${iso.slice(0, 10)}T00:00:00Z`);

function range(doc: Document): string {
  if (!doc.effective_from) return "không có ngày hiệu lực riêng";
  const end = doc.effective_to
    ? viDate(doc.effective_to)
    : doc.end_unverified
      ? "chưa xác minh"
      : "nay";
  return `${viDate(doc.effective_from)} – ${end}`;
}

/**
 * Lawyers only: when this document and the ones directly tied to it were in force, against the
 * contract's date and the assessment's. A dashed bar means the end date was never confirmed, so
 * it must not be read as "still in force". One step of relations, as stored; nothing inferred.
 */
export function LegalTimeline({
  document,
  relations,
  dates,
  onOpen,
}: {
  document: Document;
  relations: Relation[];
  dates: LegalSourceDetail["validity"];
  onOpen: (id: string) => void;
}) {
  const rows = [
    { doc: document, relation: null as Relation | null },
    ...relations.map((relation) => ({ doc: relation.document, relation })),
  ].sort((a, b) => (a.doc.effective_from ?? "9").localeCompare(b.doc.effective_from ?? "9"));
  const points = [
    ...rows.flatMap(({ doc }) => [doc.effective_from, doc.effective_to]),
    ...dates.map((d) => d.date),
  ].filter((d): d is string => !!d);
  // On its own the document's dates are already in words above.
  if (!relations.length || points.length < 2) return null;
  const [first, last] = [Math.min(...points.map(day)), Math.max(...points.map(day))];
  const pad = Math.max((last - first) * 0.05, 30 * 86_400_000);
  const [start, end] = [first - pad, last + pad];
  const at = (iso: string) => ((day(iso) - start) / (end - start)) * 100;
  const marks = dates.map((d) => ({ ...d, left: at(d.date) }));

  return (
    <details className="disclosure law-timeline">
      <summary>
        Quá trình hiệu lực
        <span className="simple-more-note">{relations.length} văn bản liên quan</span>
      </summary>
      <ul className="tl-legend small muted">
        {marks.map((mark, i) => (
          <li key={mark.basis}>
            <span className={`tl-key mark-${i}`} aria-hidden /> {VALIDITY_BASIS[mark.basis]}{" "}
            {viDate(mark.date)}
          </li>
        ))}
        {rows.some((r) => r.doc.end_unverified) && (
          <li>
            <span className="tl-key dashed" aria-hidden /> Chưa xác minh ngày hết hiệu lực
          </li>
        )}
      </ul>
      <ol>
        {rows.map(({ doc, relation }) => {
          const from = doc.effective_from;
          const left = from ? at(from) : 0;
          const right = doc.effective_to ? at(doc.effective_to) : 100;
          const words = relation && RELATION[relation.relation_type]?.[relation.direction];
          return (
            <li key={`${doc.van_ban_id}-${relation?.relation_type ?? "self"}`}>
              <div className="tl-label">
                {relation ? (
                  <button
                    type="button"
                    className="link"
                    title={doc.ten_van_ban ?? undefined}
                    onClick={() => onOpen(doc.van_ban_id)}
                  >
                    {doc.so_hieu ?? doc.ten_van_ban}
                  </button>
                ) : (
                  <b>{doc.so_hieu ?? doc.ten_van_ban}</b>
                )}
                <span className="muted small">
                  {relation ? (words ?? "có liên quan") : "văn bản đang đọc"} · {range(doc)}
                </span>
              </div>
              <div className="tl-track" aria-hidden>
                {from && (
                  <span
                    className={[
                      "tl-bar",
                      relation ? "" : "self",
                      doc.end_unverified ? "dashed" : "",
                      doc.effective_to ? "" : "open",
                    ].join(" ")}
                    style={{ left: `${left}%`, width: `${Math.max(right - left, 0.8)}%` }}
                  />
                )}
                {marks.map((mark, i) => (
                  <span key={mark.basis} className={`tl-mark mark-${i}`} style={{ left: `${mark.left}%` }} />
                ))}
              </div>
              {relation?.scope && <p className="small muted">{relation.scope}</p>}
            </li>
          );
        })}
      </ol>
    </details>
  );
}
