import {
  createContext,
  type ReactNode,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";

import type { LegalSourceDetail } from "../../shared/api/client";
import { useLegalSource } from "../../shared/api/queries";
import { useWorkspaceMode } from "../../shared/auth";
import { Icon } from "../../shared/components/icons";
import { Disclosure, Notice } from "../../shared/components/ui";
import { viDate } from "./explain";
import { citationText, lawParagraphs, legalSourceUrl, VALIDITY_BASIS } from "./lawText";
import { LegalTimeline } from "./LegalTimeline";

type Document = NonNullable<LegalSourceDetail["document"]>;

const LawContext = createContext<{ open: (id: string) => void; close: () => void } | null>(null);

/** Opens a law beside the report; null outside one, so callers can fall back to a link. */
export const useLawDrawer = () => useContext(LawContext);

/**
 * Laws open in place, with their full stored text, instead of sending the reader to another
 * site. Not modal: the report stays readable and clickable next to it.
 */
export function LegalDrawerProvider({
  baoCaoId,
  children,
}: {
  baoCaoId: string;
  children: ReactNode;
}) {
  // Laws opened one from another; the last is on screen, "back" returns to the previous one.
  const [trail, setTrail] = useState<string[]>([]);
  const opener = useRef<HTMLElement | null>(null);
  const open = useCallback((id: string) => {
    opener.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    setTrail([id]);
  }, []);
  const close = useCallback(() => setTrail([]), []);
  const dismiss = () => {
    close();
    if (opener.current?.isConnected) opener.current.focus();
  };
  const value = useMemo(() => ({ open, close }), [open, close]);
  const current = trail.at(-1);
  return (
    <LawContext.Provider value={value}>
      {children}
      {current && (
        <LegalDrawer
          baoCaoId={baoCaoId}
          id={current}
          onOpen={(id) => setTrail((ids) => [...ids, id])}
          onBack={trail.length > 1 ? () => setTrail((ids) => ids.slice(0, -1)) : undefined}
          onClose={dismiss}
        />
      )}
    </LawContext.Provider>
  );
}

function LegalDrawer({
  baoCaoId,
  id,
  onOpen,
  onBack,
  onClose,
}: {
  baoCaoId: string;
  id: string;
  onOpen: (id: string) => void;
  onBack?: () => void;
  onClose: () => void;
}) {
  const { data, error } = useLegalSource(baoCaoId, id);
  const panel = useRef<HTMLDivElement>(null);
  const latest = useRef(onClose);
  latest.current = onClose;
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      // A dialog opened on top handles its own Escape.
      if (event.key === "Escape" && !document.querySelector("dialog[open]")) latest.current();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
  useEffect(() => {
    panel.current?.scrollTo(0, 0);
    panel.current?.focus({ preventScroll: true });
  }, [id]);

  return (
    <aside className="drawer law" role="dialog" aria-label="Điều luật">
      <header className="drawer-head">
        {onBack && (
          <button type="button" className="button" onClick={onBack}>
            ← Quay lại
          </button>
        )}
        <strong>{data?.kind === "DOCUMENT" ? "Văn bản pháp luật" : "Điều luật"}</strong>
        <button type="button" className="button" onClick={onClose}>
          Đóng
        </button>
      </header>
      {/* Focused on opening, so the arrow keys scroll the text. */}
      <div ref={panel} className="drawer-body" tabIndex={-1}>
      {error ? (
        <Notice tone="warn">Chưa mở được điều luật này. Thử lại sau ít phút.</Notice>
      ) : !data ? (
        <div aria-busy="true" className="law-loading">
          {[60, 90, 100, 95, 80].map((width) => (
            <span key={width} className="skeleton sk-line" style={{ width: `${width}%` }} />
          ))}
        </div>
      ) : (
        <LawBody source={data} onOpen={onOpen} />
      )}
      </div>
    </aside>
  );
}

function LawBody({ source, onOpen }: { source: LegalSourceDetail; onOpen: (id: string) => void }) {
  const lawyer = useWorkspaceMode() === "lawyer";
  const doc = source.document;
  const isDocument = source.kind === "DOCUMENT";
  const others = source.cited_articles.filter((a) => a.id !== source.id);
  const href = legalSourceUrl(source.url, [doc?.so_hieu, doc?.ten_van_ban].filter(Boolean).join(" "));
  const stored = !!href && !href.startsWith("https://www.google.com/search");
  const articles = (
    <ul className="law-articles">
      {others.map((a) => (
        <li key={a.id}>
          <button type="button" className="link" onClick={() => onOpen(a.id)}>
            {a.title}
          </button>
        </li>
      ))}
    </ul>
  );
  return (
    <>
      <h2 className="law-title">{source.title}</h2>
      {doc && (
        <p className="law-doc">
          {!isDocument && doc.ten_van_ban}
          {doc.so_hieu && <span className="muted">{!isDocument && " · "}{doc.so_hieu}</span>}
        </p>
      )}
      <Validity source={source} />
      <div className="law-actions">
        <CopyCitation source={source} />
        {href && (
          <a className="button" href={href} target="_blank" rel="noreferrer">
            {stored ? "Mở văn bản gốc" : "Tìm văn bản gốc"}
          </a>
        )}
      </div>

      {lawyer && doc && (
        <LegalTimeline
          document={doc}
          relations={source.relations}
          dates={source.validity}
          onOpen={onOpen}
        />
      )}
      {source.text ? (
        <section className="law-text" aria-label="Nội dung điều luật">
          {source.text_note && (
            <Notice tone="warn">
              {source.text_note === "OCR"
                ? "Nội dung dưới đây được nhận dạng từ ảnh, có thể sai chữ. Hãy đọc văn bản gốc."
                : "Nội dung dưới đây có thể chưa đủ. Hãy đọc văn bản gốc."}
            </Notice>
          )}
          {lawParagraphs(source.text).map((paragraph, i) => (
            <p key={i}>{paragraph}</p>
          ))}
          {source.text_source && (
            <p className="small muted">
              Nội dung theo{" "}
              <a href={source.text_source.url} target="_blank" rel="noreferrer">
                {source.text_source.name}
              </a>
              .
            </p>
          )}
        </section>
      ) : (
        !isDocument && <p className="muted">Kho luật chưa có nội dung của điều này.</p>
      )}

      {isDocument &&
        (others.length > 0 ? (
          <section>
            <h3>Các điều báo cáo này dùng</h3>
            {articles}
          </section>
        ) : (
          <p className="muted small">Báo cáo chỉ dẫn tên văn bản này, không dẫn điều cụ thể.</p>
        ))}

      {!isDocument && others.length > 0 && (
        <Disclosure summary={`${others.length} điều khác của văn bản này trong báo cáo`}>
          {articles}
        </Disclosure>
      )}
      <p className="law-note">
        Nội dung và tình trạng hiệu lực lấy từ kho luật mà báo cáo này đã dùng
        {doc?.checked_at && `, kiểm tra ngày ${viDate(doc.checked_at.slice(0, 10))}`}. Văn bản ban
        hành sau đó có thể chưa có. Hãy đối chiếu văn bản gốc trước khi trích dẫn chính thức.
      </p>
    </>
  );
}

const STATE: Record<LegalSourceDetail["validity"][number]["state"], { tone: string; text: string }> = {
  IN_FORCE: { tone: "good", text: "Có hiệu lực" },
  EXPIRED: { tone: "warn", text: "Đã hết hiệu lực" },
  NOT_YET: { tone: "warn", text: "Chưa có hiệu lực" },
  UNKNOWN: { tone: "unknown", text: "Chưa xác định được" },
};

function effectiveRange(doc: Document): string | null {
  if (doc.consolidated) return "Đây là bản hợp nhất để tra cứu, không có ngày hiệu lực riêng.";
  if (!doc.effective_from) return "Kho luật chưa có ngày hiệu lực của văn bản này.";
  const from = `Hiệu lực từ ${viDate(doc.effective_from)}`;
  if (doc.effective_to) return `${from}, hết hiệu lực từ ${viDate(doc.effective_to)}.`;
  if (doc.end_unverified) return `${from}. Văn bản đã cũ, chưa xác minh được ngày hết hiệu lực.`;
  return `${from}.`;
}

function Validity({ source }: { source: LegalSourceDetail }) {
  const doc = source.document;
  if (!doc) return null;
  return (
    <section className="law-validity" aria-label="Tình trạng hiệu lực">
      {source.validity.length > 0 && !doc.consolidated && (
        <dl>
          {source.validity.map((v) => (
            <div key={v.basis}>
              <dt>
                {VALIDITY_BASIS[v.basis]} {viDate(v.date)}
              </dt>
              <dd>
                <span className={`badge tone-${STATE[v.state].tone}`}>{STATE[v.state].text}</span>
              </dd>
            </div>
          ))}
        </dl>
      )}
      <p>
        {effectiveRange(doc)}
        {doc.amendment === "PARTIAL" &&
          " Văn bản đã được sửa đổi một phần; nội dung dưới đây có thể chưa gồm phần sửa đổi."}
        {doc.amendment === "PARENT" &&
          " Văn bản chứa phụ lục này đã được sửa đổi; chưa xác minh phần sửa đổi có áp dụng cho phụ lục hay không."}
        {doc.amendment === "UNVERIFIED" && " Chưa xác minh hết các lần sửa đổi của văn bản này."}
      </p>
    </section>
  );
}

function CopyCitation({ source }: { source: LegalSourceDetail }) {
  const [state, setState] = useState<"idle" | "done" | "failed">("idle");
  useEffect(() => {
    if (state === "idle") return;
    const timer = setTimeout(() => setState("idle"), 2500);
    return () => clearTimeout(timer);
  }, [state]);
  const text = citationText(source);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setState("done");
    } catch {
      setState("failed"); // clipboard blocked by the browser or an insecure address
    }
  };
  return (
    <button type="button" className="button" title={text} onClick={() => void copy()}>
      {state === "done" && <Icon name="check" />}
      <span aria-live="polite">
        {state === "done"
          ? "Đã sao chép"
          : state === "failed"
            ? "Trình duyệt chặn sao chép"
            : "Sao chép trích dẫn"}
      </span>
    </button>
  );
}
