import { useEffect, useState, type ReactNode } from "react";
import { Link, NavLink, useLocation } from "react-router-dom";

import { NotificationBell } from "../features/notifications/NotificationBell";
import { useCases, useReviewQueue } from "../shared/api/queries";
import { useCan, useWorkspaceMode } from "../shared/auth";
import { Icon } from "../shared/components/icons";
import { mockEnabled } from "../shared/env";
import { AccountMenu } from "./AccountMenu";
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
        <NavLink to="/cases" className={linkClass} title="Tất cả hợp đồng">
          <Icon name="file" />
          <span className="sb-label">Tất cả hợp đồng</span>
          {cases.data && <span className="sb-count">{cases.data.total}</span>}
        </NavLink>
        {can("uploader") && (
          <NavLink to="/upload" className={linkClass} title="Tải hợp đồng hộ khách">
            <Icon name="upload" />
            <span className="sb-label">Tải hợp đồng hộ khách</span>
          </NavLink>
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
