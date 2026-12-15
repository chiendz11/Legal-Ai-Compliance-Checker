import type { ReactNode } from "react";

import { label, type LabelKind } from "../labels";
import { displayText } from "../text";

export function StatusBadge({ kind, code }: { kind: LabelKind; code: string | null | undefined }) {
  const { text, tone } = label(kind, code);
  return (
    <span className={`badge tone-${tone}`} title={code ?? undefined}>
      {text}
    </span>
  );
}

export function Section({
  title,
  description,
  actions,
  children,
}: {
  title: string;
  description?: ReactNode;
  /** Page-level buttons shown at the right of the title. */
  actions?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section className="section">
      <header className="section-head">
        <div className="section-title">
          <h2>{title}</h2>
          {description && <p className="muted">{description}</p>}
        </div>
        {actions && <div className="section-actions">{actions}</div>}
      </header>
      {children}
    </section>
  );
}

/** Scrolls horizontally inside its own box so wide tables never widen the page on phones. */
/** `cards`: on a narrow screen each row becomes a card (first cell: name, last cell: buttons). */
export function Table({ children, cards }: { children: ReactNode; cards?: boolean }) {
  return (
    <div className={`table-wrap${cards ? " cards" : ""}`}>
      <table className="table">{children}</table>
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="empty">{children}</p>;
}

export function Notice({ tone, children }: { tone: "warn" | "info" | "bad"; children: ReactNode }) {
  return (
    <div className={`notice tone-${tone}`} role="note">
      {children}
    </div>
  );
}

/** Field list that shows null explicitly; unknown facts must stay visible as unknown. */
export function Fields({ rows }: { rows: [string, ReactNode][] }) {
  return (
    <dl className="fields">
      {rows.map(([key, value]) => (
        <div key={key}>
          <dt>{key}</dt>
          <dd>{value ?? <span className="null">chưa có</span>}</dd>
        </div>
      ))}
    </dl>
  );
}

export function Value({ value }: { value: unknown }) {
  if (value === null || value === undefined) return <span className="null">chưa có</span>;
  if (value === "UNKNOWN")
    return (
      <span className="null" title="UNKNOWN">
        chưa xác định
      </span>
    );
  if (typeof value === "boolean") return <>{value ? "Có" : "Không"}</>;
  if (typeof value === "object") return <code>{JSON.stringify(value)}</code>;
  return <>{displayText(String(value))}</>;
}

export function Ids({ ids, empty = "—" }: { ids: string[] | undefined; empty?: string }) {
  if (!ids?.length) return <span className="muted">{empty}</span>;
  return (
    <span className="ids">
      {ids.map((id) => (
        <code key={id}>{id}</code>
      ))}
    </span>
  );
}

/** Contract quote with its chunk and character span, so a reviewer can trace it to the source. */
export function Quote({
  text,
  chunkId,
  start,
  end,
  pages,
  onOpen,
}: {
  text: string;
  chunkId: string;
  start?: number;
  end?: number;
  pages?: string;
  onOpen?: () => void;
}) {
  return (
    <figure className="quote">
      <blockquote>{displayText(text)}</blockquote>
      <figcaption>
        {/* The reader's name for a passage; its ID and character span stay in the tooltip. */}
        <span
          title={start !== undefined && end !== undefined ? `${chunkId} · ${start}–${end}` : chunkId}
        >
          {/_0*(\d+)$/.test(chunkId) ? `Đoạn ${chunkId.match(/_0*(\d+)$/)![1]}` : chunkId}
        </span>
        {pages && <span>{pages}</span>}
        {onOpen && (
          <button type="button" className="link" onClick={onOpen}>
            Xem trong hợp đồng
          </button>
        )}
      </figcaption>
    </figure>
  );
}

export function Disclosure({ summary, children }: { summary: ReactNode; children: ReactNode }) {
  return (
    <details className="disclosure">
      <summary>{summary}</summary>
      <div className="disclosure-body">{children}</div>
    </details>
  );
}

export function JsonBlock({ value }: { value: unknown }) {
  return <pre className="json">{JSON.stringify(value, null, 2)}</pre>;
}

/** Why a load failed, in words a reader can act on (status and envelope only; no guessing). */
function loadErrorText(error: unknown): string {
  const status = (error as { status?: number }).status;
  const enveloped = Boolean((error as { body?: { error?: unknown } }).body?.error);
  if (status === 404) return "Không tìm thấy dữ liệu này. Đường dẫn có thể sai hoặc mục đã bị xóa.";
  if (status === 401) return "Phiên đăng nhập đã hết. Hãy đăng nhập lại.";
  if (status === 403) return "Tài khoản của bạn không có quyền xem mục này.";
  // The dev proxy answers 5xx without an API envelope when the backend is down.
  if (status === undefined || (status >= 500 && !enveloped))
    return "Không kết nối được máy chủ. Kiểm tra máy chủ đang chạy rồi thử lại.";
  return "Máy chủ gặp lỗi khi tải dữ liệu. Thử lại sau ít phút.";
}

export function LoadState({
  error,
  children,
  onRetry,
}: {
  error: unknown;
  children?: ReactNode;
  onRetry?: () => void;
}) {
  if (error) {
    const status = (error as { status?: number }).status;
    // The HTTP status stays in the tooltip for engineers; readers get the sentence.
    return (
      <Notice tone="bad">
        <span title={status ? `HTTP ${status}` : "Không có phản hồi"}>{loadErrorText(error)}</span>{" "}
        <button
          type="button"
          className="link"
          onClick={onRetry ?? (() => window.location.reload())}
        >
          Thử lại
        </button>
      </Notice>
    );
  }
  return <p className="muted">{children ?? "Đang tải…"}</p>;
}

const VIETNAMESE = /[ăâđêôơưàáạảãèéẹẻẽìíịỉĩòóọỏõùúụủũỳýỵỷỹ]/i;

/**
 * Explanations written by the reasoning modules. Vietnamese text reads as prose; English
 * technical traces (e.g. "INSUFFICIENT: mandatory criterion findings=[...]") are kept intact but
 * folded away, since the status badge and counts already say the same thing in Vietnamese.
 */
// "Q3", "Q9–Q10", "các đoạn Q24 và Q27": numbers of the quotes the AI was given.
const QUOTE_LABELS =
  /(^|.\s*)(?:các (?:dòng|đoạn|trích đoạn) )?\bQ\d+(?:\s*[–-]\s*Q?\d+)?(?:(?:, | và )Q\d+(?:\s*[–-]\s*Q?\d+)?)*/gi;

/** Engine prefixes and markers that mean nothing to a reader. */
export function stripEngineMarks(text: string): string {
  return text
    .replace(/Conclusion target:[^.]*\.\s*/g, "")
    .replace(/\[(?:MACHINE_DRAFT_REVIEW|BACKEND_LANGUAGE_CHECK)\]\s*/g, "")
    .replace(QUOTE_LABELS, (_, before: string) =>
      /^$|[.:;]\s*$/.test(before) ? `${before}Hợp đồng` : `${before}hợp đồng`,
    )
    .trim();
}

export function MachineText({ text: raw }: { text: string | null | undefined }) {
  const text = raw ? stripEngineMarks(raw) : raw;
  if (!text) return null;
  if (VIETNAMESE.test(text)) return <p>{text}</p>;
  return (
    <details className="machine-note">
      <summary>Chi tiết kỹ thuật (dành cho kỹ sư)</summary>
      <p>{text}</p>
    </details>
  );
}

/** A requirement shown by its plain-language name, with the code kept small for reference. */
export function RequirementTitle({ name, code }: { name: string | null; code: string }) {
  // The code stays available on hover for engineers; readers see the name only.
  if (!name) return <span title={code}>Quy định chưa có tên trong kho tri thức</span>;
  return (
    <span className="requirement-title" title={code}>
      {name}
    </span>
  );
}
