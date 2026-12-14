import { createContext, useContext } from "react";

import type { LegalBasisItem } from "../../shared/api/client";
import { useLawDrawer } from "./LegalDrawer";
import { legalSourceUrl, validityTag } from "./lawText";

/** Legal-basis display records by ID; empty until loaded (chips then fall back to raw IDs). */
export const LegalBasisContext = createContext<Map<string, LegalBasisItem>>(new Map());

function chipText(item: LegalBasisItem): string {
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

function tooltip(item: LegalBasisItem): string {
  return [
    item.id,
    item.kind === "REQUIREMENT_VERSION" || item.kind === "ARTICLE" ? item.title : null,
    item.document?.ten_van_ban,
    item.effective_from && `Hiệu lực từ ${item.effective_from}${item.effective_to ? ` đến ${item.effective_to}` : ""}`,
    item.excerpt,
    item.verification && `Xác minh: ${item.verification}`,
  ]
    .filter(Boolean)
    .join("\n");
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
          {known.size ? "văn bản chưa có trong kho tri thức" : "đang tải…"}
        </span>
      )}
      {distinctBasis(found).map(({ id, item, text, pending }) => {
        const href = law ? null : legalSourceUrl(item.url, searchText(item));
        const validity = validityTag(item);
        return (
          <span key={id} className="basis" title={tooltip(item)}>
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
          </span>
        );
      })}
    </span>
  );
}
