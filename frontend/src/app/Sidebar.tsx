import { useEffect, useState, type ReactNode } from "react";
import { Link, NavLink, useLocation } from "react-router-dom";

import { NotificationBell } from "../features/notifications/NotificationBell";
import { useCases, useHealth, useLogout, useReviewQueue } from "../shared/api/queries";
import {
  setDevWorkspace,
  signedIn,
  useCan,
  useCurrentSession,
  useWorkspaceMode,
} from "../shared/auth";
import { Icon } from "../shared/components/icons";
import { mockEnabled } from "../shared/env";
import { ModeSwitch } from "../shared/viewMode";
import { ClientSidebar } from "./ClientSidebar";

const COLLAPSE_KEY = "lc.sidebar.collapsed";

export type SidebarProps = { collapsed: boolean; onToggle: () => void; onMenu: () => void };

/**
 * App frame shared by both workspaces: one vertical sidebar and the page beside it. The
 * sidebar is the client's contract history (ChatGPT-like) or the law office's navigation.
 */
export function AppShell({ children }: { children: ReactNode }) {
  const workspace = useWorkspaceMode();
  const [collapsed, setCollapsed] = useState(() => localStorage.getItem(COLLAPSE_KEY) === "1");
  const [menuOpen, setMenuOpen] = useState(false);
  const location = useLocation();
  useEffect(() => setMenuOpen(false), [location.pathname]);
  const toggle = () => {
    localStorage.setItem(COLLAPSE_KEY, collapsed ? "0" : "1");
    setCollapsed(!collapsed);
  };
  // Reading a report beside its PDF needs the room: fold the sidebar to icons meanwhile,
  // without changing the saved preference.
  const splitView = new URLSearchParams(location.search).get("view") === "split";
  const folded = collapsed || splitView;
  const classes = [
    "app",
    `ws-${workspace}`,
    folded && "collapsed",
    menuOpen && "menu-open",
  ].filter(Boolean);
  const props = { collapsed: folded, onToggle: toggle, onMenu: () => setMenuOpen(!menuOpen) };
  return (
    <div className={classes.join(" ")}>
      {workspace === "client" ? <ClientSidebar {...props} /> : <LawyerSidebar {...props} />}
      <main className="main">
        <div className="view">{children}</div>
      </main>
    </div>
  );
}

export function SidebarHead({ collapsed, onToggle, onMenu, home }: SidebarProps & { home: string }) {
  return (
    <div className="sb-head">
      <Link to="/" className="logo" aria-label={`Legal Checker – ${home}`}>
        <span className="logo-mark">
          <i />
        </span>
        <span>Legal Checker</span>
      </Link>
      <button
        type="button"
        className="circle-btn sb-collapse"
        onClick={onToggle}
        aria-label={collapsed ? "Mở rộng thanh bên" : "Thu gọn thanh bên"}
        title={collapsed ? "Mở rộng thanh bên" : "Thu gọn thanh bên"}
      >
        <Icon name="panel" />
      </button>
      <button type="button" className="circle-btn sb-menu" onClick={onMenu} aria-label="Tài khoản">
        <Icon name="menu" />
      </button>
    </div>
  );
}

/** Law office: review queue first, then all files, uploads on a client's behalf and help. */
function LawyerSidebar(props: SidebarProps) {
  const can = useCan();
  const cases = useCases({ page_size: 1 }); // only the total, for the count
  const lawyer = can("reviewer") || can("publisher");
  const queue = useReviewQueue({ status: "SUBMITTED", page_size: 1 }, lawyer && !mockEnabled);
  const linkClass = ({ isActive }: { isActive: boolean }) => (isActive ? "sb-link active" : "sb-link");
  const waiting = queue.data?.summary_counts.submitted ?? 0;
  return (
    <aside className="sidebar" aria-label="Điều hướng chính">
      <SidebarHead {...props} home="về hàng đợi thẩm định" />
      <nav className="sb-nav">
        <NavLink to="/" end className={linkClass} title="Hàng đợi thẩm định">
          <Icon name="inbox" />
          <span className="sb-label">Hàng đợi thẩm định</span>
          {waiting > 0 && <span className="sb-count hot">{waiting}</span>}
        </NavLink>
        <NavLink to="/cases" className={linkClass} title="Tất cả hồ sơ">
          <Icon name="file" />
          <span className="sb-label">Tất cả hồ sơ</span>
          {cases.data && <span className="sb-count">{cases.data.total}</span>}
        </NavLink>
        {can("uploader") && (
          <NavLink to="/upload" className={linkClass} title="Tải hợp đồng hộ khách">
            <Icon name="upload" />
            <span className="sb-label">Tải hợp đồng hộ khách</span>
          </NavLink>
        )}
        <NavLink to="/help" className={linkClass} title="Hướng dẫn">
          <Icon name="help" />
          <span className="sb-label">Hướng dẫn</span>
        </NavLink>
      </nav>
      <div className="sb-foot">
        <div className="sb-mode">
          <span className="sb-mode-label">Chế độ hiển thị</span>
          <ModeSwitch />
        </div>
        <DevWorkspaceSwitch />
        <ServerStatus />
        <div className="sb-foot-row">
          <UserBox />
          <NotificationBell />
        </div>
      </div>
    </aside>
  );
}

export function ServerStatus() {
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

/** AUTH_MODE=off only: preview the client portal or the law-office workspace. */
export function DevWorkspaceSwitch() {
  const session = useCurrentSession();
  const workspace = useWorkspaceMode();
  if (!session || signedIn(session)) return null;
  return (
    <div className="sb-mode sb-dev" title="Chỉ có khi AUTH_MODE=off (phát triển/kiểm thử)">
      <span className="sb-mode-label">Xem góc nhìn (dev)</span>
      <div className="mode-switch" role="group" aria-label="Xem góc nhìn">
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
  );
}

export function initials(name: string) {
  return name
    .split(/\s+/)
    .filter(Boolean)
    .map((word) => word[0])
    .slice(-2)
    .join("")
    .toUpperCase();
}

export function UserBox() {
  const data = useCurrentSession();
  const logout = useLogout();
  const workspace = useWorkspaceMode();
  const [broken, setBroken] = useState(false);
  if (!data) return null;
  const role = !signedIn(data)
    ? "Chế độ dev · đủ quyền"
    : workspace === "lawyer"
      ? data.roles.includes("publisher")
        ? "Luật sư · phát hành"
        : "Luật sư · thẩm định"
      : "Khách hàng";
  return (
    <div className="sb-user">
      {data.avatar_url && !broken ? (
        <img
          className="av av-img"
          src={data.avatar_url}
          alt=""
          referrerPolicy="no-referrer"
          onError={() => setBroken(true)}
        />
      ) : (
        <span className="av" aria-hidden="true">
          {initials(data.display_name)}
        </span>
      )}
      <span
        className="who"
        title={`${data.email ?? data.actor_id} · ${data.tenant_id} · ${data.roles.join(", ") || "không có quyền"}`}
      >
        <b>{data.display_name}</b>
        <span>{role}</span>
      </span>
      {signedIn(data) && (
        <button
          type="button"
          className="circle-btn solid"
          aria-label="Đăng xuất"
          title="Đăng xuất"
          disabled={logout.isPending}
          onClick={() => logout.mutate()}
        >
          <Icon name="logout" />
        </button>
      )}
    </div>
  );
}
