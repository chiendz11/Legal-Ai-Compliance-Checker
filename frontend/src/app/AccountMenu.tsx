import { useRef, useState } from "react";
import { Link } from "react-router-dom";

import { useHealth, useLogout } from "../shared/api/queries";
import { setDevWorkspace, signedIn, useCurrentSession, useWorkspaceMode } from "../shared/auth";
import { Icon } from "../shared/components/icons";
import { mockEnabled } from "../shared/env";
import { useDismiss } from "../shared/useDismiss";
import { ModeSwitch } from "../shared/viewMode";

function initials(name: string) {
  return name
    .split(/\s+/)
    .filter(Boolean)
    .map((word) => word[0])
    .slice(-2)
    .join("")
    .toUpperCase();
}

/**
 * The account row at the foot of both sidebars. Everything that is set once and rarely
 * touched again (view, help, sign out) opens from it, so the sidebar itself stays short.
 */
export function AccountMenu() {
  const session = useCurrentSession();
  const workspace = useWorkspaceMode();
  const logout = useLogout();
  const [open, setOpen] = useState(false);
  const [broken, setBroken] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  useDismiss(open, box, () => setOpen(false));
  if (!session) return null;
  const account = signedIn(session);
  const lawyer = workspace === "lawyer";
  const role = !account
    ? "Chế độ dev · đủ quyền"
    : lawyer
      ? session.roles.includes("publisher")
        ? "Luật sư · phát hành"
        : "Luật sư · thẩm định"
      : null; // a client needs no label for being a client
  return (
    <div className="account" ref={box}>
      {open && (
        <div id="account-menu" className="account-menu" role="group" aria-label="Tài khoản">
          {!account && (
            <div className="sb-mode" title="Chỉ có khi AUTH_MODE=off (phát triển/kiểm thử)">
              <span className="sb-mode-label">Góc nhìn (dev)</span>
              <div className="mode-switch" role="group" aria-label="Góc nhìn">
                {(
                  [
                    ["client", "Khách hàng"],
                    ["lawyer", "Luật sư"],
                  ] as const
                ).map(([value, text]) => (
                  <button
                    key={value}
                    type="button"
                    aria-pressed={workspace === value}
                    onClick={() => setDevWorkspace(value)}
                  >
                    {text}
                  </button>
                ))}
              </div>
            </div>
          )}
          {lawyer && (
            <div className="sb-mode">
              <span className="sb-mode-label">Chế độ hiển thị</span>
              <ModeSwitch />
            </div>
          )}
          <Link to="/help" className="account-item" onClick={() => setOpen(false)}>
            <Icon name="help" /> Hướng dẫn
          </Link>
          {lawyer && <ServerStatus />}
          {account && (
            <button
              type="button"
              className="account-item danger-item"
              disabled={logout.isPending}
              onClick={() => logout.mutate()}
            >
              <Icon name="logout" /> Đăng xuất
            </button>
          )}
        </div>
      )}
      <button
        type="button"
        className="account-btn"
        aria-expanded={open}
        aria-controls="account-menu"
        aria-label={`Tài khoản: ${session.display_name}`}
        title={`${session.email ?? session.actor_id} · ${session.tenant_id} · ${session.roles.join(", ") || "không có quyền"}`}
        onClick={() => setOpen(!open)}
      >
        {session.avatar_url && !broken ? (
          <img
            className="av av-img"
            src={session.avatar_url}
            alt=""
            referrerPolicy="no-referrer"
            onError={() => setBroken(true)}
          />
        ) : (
          <span className="av" aria-hidden="true">
            {initials(session.display_name)}
          </span>
        )}
        <span className="who">
          <b>{session.display_name}</b>
          {role && <span>{role}</span>}
        </span>
        <span className="account-caret">
          <Icon name="chevronsUpDown" />
        </span>
      </button>
    </div>
  );
}

function ServerStatus() {
  const health = useHealth();
  const online = health.data?.status === "ok";
  const text = mockEnabled
    ? "Dữ liệu mẫu (mock)"
    : online
      ? "Máy chủ đang hoạt động"
      : health.isPending
        ? "Đang kết nối máy chủ…"
        : "Không kết nối được máy chủ";
  return (
    <div className="sb-status" title={health.data ? `schema ${health.data.schema_version}` : text}>
      <i className={`status-dot${online ? " ok" : health.isPending ? "" : " down"}`} />
      <span>{text}</span>
    </div>
  );
}
