import { useMemo, useState } from "react";
import { Link, NavLink, useLocation } from "react-router-dom";

import type { CaseRecord } from "../shared/api/client";
import { useCases } from "../shared/api/queries";
import { Icon } from "../shared/components/icons";
import { DevWorkspaceSwitch, SidebarHead, type SidebarProps, UserBox } from "./Sidebar";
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
  draft: "Bản nháp AI (riêng tư)",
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
  ["older", "Trước đó"],
] as const;

/**
 * Client portal sidebar, like an AI-assistant history: a big "new check" button, a quick
 * search and only this client's own contracts, each with a status dot.
 */
export function ClientSidebar(props: SidebarProps) {
  const [search, setSearch] = useState("");
  const cases = useCases({ page_size: 100, q: search.trim() || undefined });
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
      <Link className="button primary sb-cta" to="/" title="Kiểm tra hợp đồng mới">
        <Icon name="plus" />
        <span className="sb-label">Kiểm tra hợp đồng mới</span>
      </Link>
      <label className="sb-search">
        <Icon name="search" />
        <input
          type="search"
          value={search}
          placeholder="Tìm hợp đồng…"
          aria-label="Tìm hợp đồng theo tên"
          onChange={(e) => setSearch(e.target.value)}
        />
      </label>
      <nav className="sb-history" aria-label="Hợp đồng của tôi">
        {cases.isPending ? (
          <p className="muted small sb-label">Đang tải…</p>
        ) : items.length === 0 ? (
          <p className="muted small sb-label">
            {search ? "Không tìm thấy hợp đồng." : "Chưa có hợp đồng nào. Tải lên để bắt đầu."}
          </p>
        ) : (
          GROUPS.map(([key, title]) => {
            const list = grouped.get(key);
            if (!list?.length) return null;
            return (
              <div key={key} className="sb-group">
                <p className="sb-group-title sb-label">{title}</p>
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
        <ul className="stage-legend sb-label" aria-label="Chú thích trạng thái">
          {(["analysing", "draft", "lawyer", "official", "declined"] as const).map((stage) => (
            <li key={stage}>
              <i className={`stage-dot stage-${stage}`} aria-hidden="true" />
              {STAGE_TEXT[stage]}
            </li>
          ))}
        </ul>
        <DevWorkspaceSwitch />
        <NavLink to="/help" className="sb-link" title="Hướng dẫn">
          <Icon name="help" />
          <span className="sb-label">Hướng dẫn</span>
        </NavLink>
        <div className="sb-foot-row">
          <UserBox />
          <NotificationBell />
        </div>
      </div>
    </aside>
  );
}
