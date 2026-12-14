import { useEffect, useState } from "react";
import { Link } from "react-router-dom";

import type { ReviewQueueItem, ReviewRequestStatus } from "../../shared/api/client";
import { type ReviewQueueQuery, useReviewQueue } from "../../shared/api/queries";
import { Icon } from "../../shared/components/icons";
import { Empty, LoadState, Section, Table } from "../../shared/components/ui";
import { mockEnabled } from "../../shared/env";

const TABS = [
  { id: "pending", text: "Chờ tiếp nhận", query: { status: "SUBMITTED" } },
  { id: "mine", text: "Của tôi", query: { mine: true } },
  { id: "all", text: "Toàn văn phòng", query: {} },
  { id: "published", text: "Đã phát hành", query: { status: "COMPLETED" } },
] as const satisfies readonly { id: string; text: string; query: ReviewQueueQuery }[];

type TabId = (typeof TABS)[number]["id"];

export const REQUEST_STATUS: Record<ReviewRequestStatus, { text: string; tone: string }> = {
  SUBMITTED: { text: "Chờ tiếp nhận", tone: "warn" },
  IN_REVIEW: { text: "Đang thẩm định", tone: "info" },
  DECLINED: { text: "Đã từ chối", tone: "bad" },
  COMPLETED: { text: "Đã phát hành", tone: "good" },
};

const dateTime = (value: string) =>
  new Date(value).toLocaleString("vi-VN", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });

/** Where the row's button goes: the report to read (and accept), or the review desk. */
function target(item: ReviewQueueItem): { to: string; text: string; primary: boolean } | null {
  const report = item.latest_report_id;
  if (item.status === "COMPLETED") {
    const id = item.published_bao_cao_id ?? report;
    return id ? { to: `/reports/${id}`, text: "Xem bản chính thức", primary: false } : null;
  }
  if (!report) {
    const run = item.latest_run_id ?? item.run_id;
    return { to: `/cases/${item.ca_id}/runs/${run}`, text: "Xem tiến trình", primary: false };
  }
  if (item.status === "SUBMITTED") return { to: `/reports/${report}`, text: "Xem & Tiếp nhận", primary: true };
  if (item.status === "IN_REVIEW")
    return { to: `/reports/${report}?tab=review&view=split`, text: "Mở bàn thẩm định", primary: true };
  return { to: `/reports/${report}`, text: "Xem báo cáo", primary: false };
}

/** The lawyer's home: requests clients sent for review, newest first. */
export function ReviewQueuePage() {
  const [tab, setTab] = useState<TabId>("pending");
  const [search, setSearch] = useState("");
  const [q, setQ] = useState("");
  const [page, setPage] = useState(1);
  useEffect(() => {
    const timer = setTimeout(() => {
      setQ(search.trim());
      setPage(1);
    }, 300);
    return () => clearTimeout(timer);
  }, [search]);
  const query: ReviewQueueQuery = {
    ...TABS.find((t) => t.id === tab)!.query,
    ...(q ? { q } : {}),
    page,
    page_size: 20,
  };
  const { data, error, refetch } = useReviewQueue(query, !mockEnabled);
  const counts = data?.summary_counts;
  const pages = data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1;

  const kpis = [
    { label: "Chờ tiếp nhận", value: counts?.submitted, tone: "warn", icon: "inbox" },
    { label: "Đang thẩm định của tôi", value: counts?.my_in_review, tone: "info", icon: "scale" },
    { label: "Sẵn sàng phát hành", value: counts?.ready_to_publish, tone: "good", icon: "check" },
    { label: "Đã phát hành tháng này", value: counts?.completed_this_month, tone: "neutral", icon: "shield" },
  ] as const;

  return (
    <Section
      title="Hàng đợi thẩm định"
      description="Hợp đồng khách hàng đã chủ động gửi cho văn phòng. Tiếp nhận sau khi kiểm tra xung đột lợi ích, rồi rà soát và phát hành bản chính thức."
      actions={
        <Link className="button" to="/upload">
          <Icon name="upload" /> Tải hợp đồng hộ khách
        </Link>
      }
    >
      <div className="kpi-grid">
        {kpis.map((k) => (
          <div key={k.label} className={`kpi tone-${k.tone}`}>
            <span className="kpi-ico">
              <Icon name={k.icon} />
            </span>
            <span className="kpi-value">{k.value ?? "–"}</span>
            <span className="kpi-label">{k.label}</span>
          </div>
        ))}
      </div>

      <div className="queue-bar">
        <div className="tabs" role="tablist" aria-label="Lọc hàng đợi">
          {TABS.map((t) => (
            <button
              key={t.id}
              type="button"
              role="tab"
              aria-selected={tab === t.id}
              className={tab === t.id ? "active" : undefined}
              onClick={() => {
                setTab(t.id);
                setPage(1);
              }}
            >
              {t.text}
              {t.id === "pending" && !!counts?.submitted && <span className="tab-count">{counts.submitted}</span>}
            </button>
          ))}
        </div>
        <label className="queue-search">
          <Icon name="search" />
          <input
            type="search"
            placeholder="Tìm theo tên hợp đồng, khách hàng, mã ca…"
            value={search}
            maxLength={200}
            onChange={(e) => setSearch(e.target.value)}
            aria-label="Tìm hợp đồng"
          />
        </label>
      </div>

      {mockEnabled ? (
        <Empty>Hàng đợi cần máy chủ thật; chế độ dữ liệu mẫu không có yêu cầu thẩm định.</Empty>
      ) : !data ? (
        <LoadState error={error} onRetry={() => void refetch()} />
      ) : data.items.length === 0 ? (
        <Empty>
          {q
            ? "Không có hợp đồng nào khớp tìm kiếm."
            : tab === "pending"
              ? "Chưa có yêu cầu nào đang chờ tiếp nhận."
              : "Chưa có hợp đồng nào ở mục này."}
        </Empty>
      ) : (
        <>
          <Table cards>
            <thead>
              <tr>
                <th>Hợp đồng</th>
                <th>Khách hàng</th>
                <th>Gửi lúc</th>
                <th>Kết quả</th>
                <th>Trạng thái</th>
                <th aria-label="Thao tác" />
              </tr>
            </thead>
            <tbody>
              {data.items.map((item) => {
                const go = target(item);
                const status = REQUEST_STATUS[item.status];
                return (
                  <tr key={item.request_id}>
                    <td>
                      <b className="cell-title">{item.ten_tai_lieu ?? item.ca_id}</b>
                      <span className="muted small">{item.ca_id}</span>
                      {item.client_note && (
                        <span className="cell-note small" title={item.client_note}>
                          “{item.client_note}”
                        </span>
                      )}
                    </td>
                    <td>
                      <span>{item.requester_name ?? item.requested_by}</span>
                      {item.requester_email && <span className="muted small">{item.requester_email}</span>}
                    </td>
                    <td className="nowrap">{dateTime(item.created_at)}</td>
                    <td>
                      <span className="risk-pills">
                        <span className={`pill ${item.non_compliant_count ? "tone-bad" : "tone-neutral"}`}>
                          {item.non_compliant_count} không đạt
                        </span>
                        <span className={`pill ${item.high_risk_count ? "tone-warn" : "tone-neutral"}`}>
                          {item.high_risk_count} rủi ro cao
                        </span>
                      </span>
                    </td>
                    <td>
                      <span className={`badge tone-${status.tone}`}>{status.text}</span>
                    </td>
                    <td className="nowrap">
                      {go && (
                        <Link className={`button small${go.primary ? " primary" : ""}`} to={go.to}>
                          {go.text}
                        </Link>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </Table>
          {pages > 1 && (
            <div className="pager">
              <button type="button" className="button" disabled={page <= 1} onClick={() => setPage(page - 1)}>
                Trước
              </button>
              <span className="muted small">
                Trang {page}/{pages} · {data.total} hợp đồng
              </span>
              <button
                type="button"
                className="button"
                disabled={page >= pages}
                onClick={() => setPage(page + 1)}
              >
                Sau
              </button>
            </div>
          )}
        </>
      )}
    </Section>
  );
}
