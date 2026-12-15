import { useMemo, useRef, useState } from "react";
import { NavLink, useLocation } from "react-router-dom";

import type { CaseRecord } from "../shared/api/client";
import { useCases } from "../shared/api/queries";
import { Icon } from "../shared/components/icons";
import { useDismiss } from "../shared/useDismiss";
import { AccountMenu } from "./AccountMenu";
import { SidebarHead, type SidebarProps } from "./Sidebar";
import { NotificationBell } from "../features/notifications/NotificationBell";

/** Client-facing state of one contract, from the case summary (no extra request per item). */
export type ClientStage = "analysing" | "draft" | "lawyer" | "official" | "declined" | "failed";

export function clientStage(item: CaseRecord): ClientStage {
  const review = item.review_request_status ?? "NONE";
  if (item.latest_run_status === "QUEUED" || item.latest_run_status === "RUNNING")
    return "analysing";
  if (review === "COMPLETED" || item.latest_report_status === "PUBLISHED") return "official";
  if (review === "SUBMITTED" || review === "IN_REVIEW") return "lawyer";
  if (review === "DECLINED") return "declined";
  if (item.latest_run_status === "FAILED") return "failed";
  return "draft";
}

export const STAGE_TEXT: Record<ClientStage, string> = {
  analysing: "Đang phân tích",
  draft: "Báo cáo sơ bộ (chỉ bạn xem)",
  lawyer: "Chờ luật sư / đang thẩm định",
  official: "Đã được luật sư xác nhận",
  declined: "Văn phòng từ chối tiếp nhận",
  failed: "Phân tích chưa thành công",
};

/** Where an item opens: its latest report, else its run progress. */
export function caseLink(item: CaseRecord): string | null {
  if (item.latest_report_id) return `/reports/${encodeURIComponent(item.latest_report_id)}`;
  if (item.latest_run_id)
    return `/cases/${encodeURIComponent(item.case.ca_id)}/runs/${encodeURIComponent(item.latest_run_id)}`;
  return null;
}

function dayGroup(isoDate: string): "today" | "week" | "older" {
  const day = new Date(`${isoDate.slice(0, 10)}T00:00:00`);
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  const days = Math.round((today.getTime() - day.getTime()) / 86_400_000);
  if (days <= 0) return "today";
  if (days < 7) return "week";
  return "older";
}

const GROUPS = [
  ["today", "Hôm nay"],
  ["week", "7 ngày qua"],
  ["older", "Cũ hơn"],
] as const;

/** One row per dot colour: declined and failed share the red dot. */
const LEGEND: [ClientStage, string][] = [
  ["analysing", STAGE_TEXT.analysing],
  ["draft", STAGE_TEXT.draft],
  ["lawyer", STAGE_TEXT.lawyer],
  ["official", STAGE_TEXT.official],
  ["declined", "Văn phòng từ chối hoặc phân tích lỗi"],
];

/** Same query for the sidebar and the home page's recent cards, so it loads once. */
export function useClientHistory(search = "") {
  return useCases({ page_size: 100, q: search.trim() || undefined });
}

/** "Lịch sử" heading: "?" explains the dot colours, the magnifier opens the search box. */
function HistoryHead({
  search,
  onSearch,
  empty,
}: {
  search: string;
  onSearch: (text: string) => void;
  empty: boolean; // nothing to explain or search yet
}) {
  const [searching, setSearching] = useState(false);
  const toggleSearch = () => {
    if (searching) onSearch("");
    setSearching(!searching);
  };
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  useDismiss(open, box, () => setOpen(false));
  if (empty)
    return (
      <div className="sb-history-head">
        <h2 className="sb-group-title">Lịch sử</h2>
      </div>
    );
  return (
    <div className="sb-history-head">
      <div className="sb-history-title" ref={box}>
      <h2 className="sb-group-title">Lịch sử</h2>
      <button
        type="button"
        className="legend-btn"
        aria-label="Ý nghĩa các chấm màu"
        title="Ý nghĩa các chấm màu"
        aria-expanded={open}
        aria-controls="stage-legend"
        onClick={() => setOpen(!open)}
      >
        ?
      </button>
      {open && (
        <ul id="stage-legend" className="stage-legend" aria-label="Chú thích trạng thái">
          {LEGEND.map(([stage, text]) => (
            <li key={stage}>
              <i className={`stage-dot stage-${stage}`} aria-hidden="true" />
              {text}
            </li>
          ))}
        </ul>
      )}
      <button
        type="button"
        className="sb-search-btn"
        aria-label={searching ? "Đóng tìm kiếm" : "Tìm hợp đồng"}
        title={searching ? "Đóng tìm kiếm" : "Tìm hợp đồng"}
        aria-expanded={searching}
        onClick={toggleSearch}
      >
        <Icon name={searching ? "x" : "search"} />
      </button>
      </div>
      {searching && (
        <label className="sb-search">
          <Icon name="search" />
          <input
            type="text"
            autoFocus
            value={search}
            placeholder="Tìm hợp đồng…"
            aria-label="Tìm hợp đồng theo tên"
            onChange={(e) => onSearch(e.target.value)}
            onKeyDown={(e) => e.key === "Escape" && toggleSearch()}
          />
        </label>
      )}
    </div>
  );
}

/** Placeholder rows shaped like the history list while it loads. */
function HistorySkeleton() {
  return (
    <div className="sb-group" role="status" aria-label="Đang tải lịch sử">
      {[72, 88, 64, 80, 92, 70, 84, 60].map((width, i) => (
        <span key={i} className="sb-history-item" aria-hidden="true">
          <i className="skeleton sk-dot" />
          <i className="skeleton sk-line sb-label" style={{ width: `${width}%` }} />
        </span>
      ))}
    </div>
  );
}

/**
 * Client portal sidebar, like an AI-assistant history: a big "new check" button, a quick
 * search and only this client's own contracts, each with a status dot.
 */
export function ClientSidebar(props: SidebarProps) {
  const [search, setSearch] = useState("");
  const cases = useClientHistory(search);
  const location = useLocation();
  const items = cases.data?.items ?? [];
  const grouped = useMemo(() => {
    const map = new Map<string, CaseRecord[]>();
    for (const item of items) {
      const key = dayGroup(item.case.assessment_context.ngay_danh_gia);
      map.set(key, [...(map.get(key) ?? []), item]);
    }
    return map;
  }, [items]);

  return (
    <aside className="sidebar client-sidebar" aria-label="Lịch sử hợp đồng">
      <SidebarHead {...props} home="kiểm tra hợp đồng mới" />
      <nav className="sb-nav" aria-label="Điều hướng chính">
        <NavLink
          to="/"
          end
          className={({ isActive }) => (isActive ? "sb-link active" : "sb-link")}
          title="Kiểm tra hợp đồng mới"
        >
          <Icon name="edit" />
          <span className="sb-label">Kiểm tra hợp đồng mới</span>
        </NavLink>
      </nav>
      <HistoryHead
        search={search}
        onSearch={setSearch}
        empty={cases.isSuccess && items.length === 0 && !search}
      />
      <nav className="sb-history" aria-label="Hợp đồng của tôi">
        {cases.isPending ? (
          <HistorySkeleton />
        ) : cases.isError ? (
          <p className="muted small sb-label">
            Không tải được lịch sử.{" "}
            <button type="button" className="link" onClick={() => void cases.refetch()}>
              Thử lại
            </button>
          </p>
        ) : items.length === 0 ? (
          <p className="muted small sb-label">
            {search ? "Không tìm thấy hợp đồng." : "Chưa có hợp đồng."}
          </p>
        ) : (
          GROUPS.map(([key, title]) => {
            const list = grouped.get(key);
            if (!list?.length) return null;
            return (
              <div key={key} className="sb-group">
                {/* Nothing recent: the "Lịch sử" heading already names the only group. */}
                {!(key === "older" && grouped.size === 1) && (
                  <p className="sb-group-title sb-label">{title}</p>
                )}
                {list.map((item) => {
                  const href = caseLink(item);
                  const stage = clientStage(item);
                  const name = item.ten_tai_lieu ?? item.case.hop_dong_id;
                  const active = !!href && location.pathname === href.split("?")[0];
                  const content = (
                    <>
                      <i className={`stage-dot stage-${stage}`} aria-hidden="true" />
                      <span className="sb-label sb-history-name">{name}</span>
                      <span className="sr-only">{STAGE_TEXT[stage]}</span>
                    </>
                  );
                  return href ? (
                    <NavLink
                      key={item.case.ca_id}
                      to={href}
                      className={`sb-history-item${active ? " active" : ""}`}
                      title={`${name} · ${STAGE_TEXT[stage]}`}
                    >
                      {content}
                    </NavLink>
                  ) : (
                    <span
                      key={item.case.ca_id}
                      className="sb-history-item"
                      title={`${name} · chưa phân tích`}
                    >
                      {content}
                    </span>
                  );
                })}
              </div>
            );
          })
        )}
      </nav>
      <div className="sb-foot">
        <div className="sb-foot-row">
          <AccountMenu />
          <NotificationBell />
        </div>
      </div>
    </aside>
  );
}
