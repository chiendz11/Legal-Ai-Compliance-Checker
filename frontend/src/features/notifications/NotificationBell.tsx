import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";

import type { NotificationRecord } from "../../shared/api/client";
import {
  useMarkAllNotificationsRead,
  useMarkNotificationRead,
  useNotifications,
} from "../../shared/api/queries";
import { Icon } from "../../shared/components/icons";
import { mockEnabled } from "../../shared/env";

const KIND_TONE: Record<NotificationRecord["kind"], string> = {
  NEW_REVIEW_REQUEST: "info",
  REVIEW_ACCEPTED: "info",
  REVIEW_DECLINED: "bad",
  REPORT_PUBLISHED: "good",
};

function ago(iso: string) {
  const minutes = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 60_000));
  if (minutes < 1) return "vừa xong";
  if (minutes < 60) return `${minutes} phút trước`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours} giờ trước`;
  return new Date(iso).toLocaleDateString("vi-VN");
}

/** Bell with the unread count; a click opens the list, an item opens its report. */
export function NotificationBell() {
  const notifications = useNotifications(!mockEnabled);
  const markRead = useMarkNotificationRead();
  const markAll = useMarkAllNotificationsRead();
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const close = (event: MouseEvent) => {
      if (box.current && !box.current.contains(event.target as Node)) setOpen(false);
    };
    const escape = (event: KeyboardEvent) => event.key === "Escape" && setOpen(false);
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("mousedown", close);
      document.removeEventListener("keydown", escape);
    };
  }, [open]);

  if (mockEnabled || notifications.isError) return null;
  const unread = notifications.data?.unread_count ?? 0;
  const items = notifications.data?.items ?? [];

  function openItem(item: NotificationRecord) {
    if (!item.read_at) markRead.mutate(item.notification_id);
    setOpen(false);
    if (item.bao_cao_id) navigate(`/reports/${encodeURIComponent(item.bao_cao_id)}`);
  }

  return (
    <div className="bell" ref={box}>
      <button
        type="button"
        className="circle-btn bell-btn"
        aria-label={unread ? `Thông báo (${unread} chưa đọc)` : "Thông báo"}
        aria-expanded={open}
        title="Thông báo"
        onClick={() => setOpen(!open)}
      >
        <Icon name="bell" />
        {unread > 0 && <span className="bell-badge">{unread > 9 ? "9+" : unread}</span>}
      </button>
      {open && (
        <div className="bell-pop" role="dialog" aria-label="Thông báo">
          <div className="bell-head">
            <b>Thông báo</b>
            {unread > 0 && (
              <button
                type="button"
                className="link small"
                disabled={markAll.isPending}
                onClick={() => markAll.mutate()}
              >
                Đánh dấu đã đọc tất cả
              </button>
            )}
          </div>
          {items.length === 0 ? (
            <p className="muted small bell-empty">Chưa có thông báo nào.</p>
          ) : (
            <ul className="bell-list">
              {items.map((item) => (
                <li key={item.notification_id}>
                  <button
                    type="button"
                    className={`bell-item${item.read_at ? "" : " unread"}`}
                    onClick={() => openItem(item)}
                  >
                    <i className={`bell-dot tone-${KIND_TONE[item.kind]}`} aria-hidden="true" />
                    <span>
                      <b>{item.title}</b>
                      <span className="small">{item.body}</span>
                      <span className="muted small">{ago(item.created_at)}</span>
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}
