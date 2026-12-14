import { createContext, type ReactNode, useContext, useEffect, useState } from "react";
import { createPortal } from "react-dom";

import type { LegalBasisItem } from "../../shared/api/client";
import { viDate } from "./explain";
import { useLawDrawer } from "./LegalDrawer";
import { legalSourceUrl, validityTag } from "./lawText";

/** Legal-basis display records by ID; empty until loaded (chips then fall back to raw IDs). */
export const LegalBasisContext = createContext<Map<string, LegalBasisItem>>(new Map());

function chipText(item: LegalBasisItem): string {
  if (item.label) return item.label; // named for a reader by the server (legal_basis.py)
  const number = item.document?.so_hieu;
  switch (item.kind) {
    case "DOCUMENT":
      return [item.number, item.title].filter(Boolean).join(" – ");
    case "ARTICLE":
      return [item.title, number].filter(Boolean).join(", ");
    case "REQUIREMENT_VERSION":
      // The requirement itself is already the card title; name the law it comes from.
      return item.document
        ? [number, item.document.ten_van_ban].filter(Boolean).join(" – ")
        : "Quy định trong kho tri thức";
    default:
      return item.id;
  }
}

const CARD_WIDTH = 360;

/** Pointing at a law, or reaching it with Tab, shows what it is before opening it. */
function WithPreview({
  item,
  hint,
  children,
}: {
  item: LegalBasisItem;
  hint: string | null;
  children: ReactNode;
}) {
  const [at, setAt] = useState<DOMRect | null>(null);
  const hide = () => setAt(null);
  useEffect(() => {
    if (!at) return;
    // The card does not follow the page; scrolling puts it away.
    window.addEventListener("scroll", hide, true);
    return () => window.removeEventListener("scroll", hide, true);
  }, [at]);
  const law = item.kind === "DOCUMENT" ? null : item.document?.ten_van_ban;
  const below = !!at && at.top < 240;
  return (
    <span
      className={`basis${hint ? " opens" : ""}`}
      onMouseEnter={(event) => setAt(event.currentTarget.getBoundingClientRect())}
      onMouseLeave={hide}
      onFocus={(event) =>
        event.target.matches(":focus-visible") &&
        setAt(event.currentTarget.getBoundingClientRect())
      }
      onBlur={hide}
      onClick={hide}
    >
      {children}
      {at &&
        createPortal(
          <span
            className="law-card"
            role="tooltip"
            style={{
              left: Math.max(12, Math.min(at.left, window.innerWidth - CARD_WIDTH - 12)),
              ...(below ? { top: at.bottom + 6 } : { bottom: window.innerHeight - at.top + 6 }),
            }}
          >
            <b>{item.title}</b>
            {law && <span>{law}</span>}
            {(item.document?.so_hieu ?? item.number) && (
              <span>Số hiệu: {item.document?.so_hieu ?? item.number}</span>
            )}
            {item.effective_from && (
              <span>
                Hiệu lực từ {viDate(item.effective_from)}
                {item.effective_to && ` đến ${viDate(item.effective_to)}`}
              </span>
            )}
            {item.excerpt && <span className="law-card-text">{item.excerpt}</span>}
            {hint && <span className="law-card-hint">{hint}</span>}
          </span>,
          document.body,
        )}
    </span>
  );
}

function searchText(item: LegalBasisItem): string {
  const number = item.document?.so_hieu ?? item.number;
  const name = item.document?.ten_van_ban ?? (item.kind === "DOCUMENT" ? item.title : null);
  return [number && `"${number}"`, name].filter(Boolean).join(" ");
}

/** Legal sources still awaiting human review are marked; flags are never upgraded here. */
const unverified = (item: LegalBasisItem) =>
  !!item.verification && /CHUA|PENDING|UNVERIFIED/.test(item.verification);

type Chip = { id: string; item: LegalBasisItem; text: string; pending: boolean };

/**
 * The ids of one result often name the same law several times (its catalogue entry, the document
 * and the article). Readers get it once: the article when known, else the document. A source still
 * awaiting review keeps its mark on the chip that stands for it.
 */
function distinctBasis(items: [id: string, item: LegalBasisItem][]): Chip[] {
  const lawOf = (item: LegalBasisItem) =>
    item.document?.so_hieu ?? (item.kind === "DOCUMENT" ? item.number : null) ?? null;
  const withArticle = new Set(
    items.filter(([, item]) => item.kind === "ARTICLE").map(([, item]) => lawOf(item)),
  );
  const chips = new Map<string, Chip>();
  const pendingLaws = new Set<string>();
  for (const [id, item] of items) {
    const law = lawOf(item);
    if (law && item.kind !== "ARTICLE" && withArticle.has(law)) {
      if (unverified(item)) pendingLaws.add(law);
      continue;
    }
    const text = chipText(item);
    const key = law && item.kind !== "ARTICLE" ? law : text;
    const same = chips.get(key);
    if (same) same.pending ||= unverified(item);
    else chips.set(key, { id, item, text, pending: unverified(item) });
  }
  for (const chip of chips.values()) chip.pending ||= pendingLaws.has(lawOf(chip.item) ?? "");
  return [...chips.values()];
}

export function LegalBasis({ ids, empty = "—" }: { ids: string[] | undefined; empty?: string }) {
  const known = useContext(LegalBasisContext);
  const law = useLawDrawer();
  if (!ids?.length) return <span className="muted">{empty}</span>;
  const found: [string, LegalBasisItem][] = [];
  const unknown: string[] = [];
  for (const id of new Set(ids)) {
    const item = known.get(id);
    if (item && item.kind !== "UNKNOWN") found.push([id, item]);
    else unknown.push(id);
  }
  return (
    <span className="ids">
      {unknown.length > 0 && (
        <span className="basis muted" title={unknown.join("\n")}>
          {known.size ? "Văn bản chưa có trong kho tri thức" : "Đang tải…"}
        </span>
      )}
      {distinctBasis(found).map(({ id, item, text, pending }) => {
        const href = law ? null : legalSourceUrl(item.url, searchText(item));
        const validity = validityTag(item);
        return (
          <WithPreview
            key={id}
            item={item}
            hint={law ? "Bấm để đọc toàn văn" : href ? "Bấm để mở văn bản" : null}
          >
            {law ? (
              <button type="button" className="link" onClick={() => law.open(id)}>
                {text}
              </button>
            ) : href ? (
              <a href={href} target="_blank" rel="noreferrer">
                {text}
              </a>
            ) : (
              text
            )}
            {validity && <span className="tag quiet">{validity}</span>}
            {pending && <span className="tag">chưa duyệt</span>}
          </WithPreview>
        );
      })}
    </span>
  );
}
