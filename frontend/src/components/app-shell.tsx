"use client";

import {
  Activity,
  ChevronDown,
  ChevronLeft,
  Command,
  FolderKanban,
  LayoutDashboard,
  Menu,
  Moon,
  Sun,
  Workflow,
  X,
} from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";

const navigation = [
  { label: "Dashboard", href: "/", icon: LayoutDashboard },
  { label: "Projects", href: "/projects", icon: FolderKanban },
  { label: "Approvals", href: "/approvals", icon: Workflow },
];

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const [collapsed, setCollapsed] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [light, setLight] = useState(false);
  const health = useQuery({ queryKey: ["api-health"], queryFn: api.health, refetchInterval: 15_000 });
  const overview = useQuery({ queryKey: ["overview"], queryFn: api.overview, refetchInterval: 15_000 });

  useEffect(() => {
    const saved = window.localStorage.getItem("frontman-theme");
    const nextLight = saved === "light";
    setLight(nextLight);
    document.documentElement.dataset.theme = nextLight ? "light" : "dark";
  }, []);

  function toggleTheme() {
    const nextLight = !light;
    setLight(nextLight);
    document.documentElement.dataset.theme = nextLight ? "light" : "dark";
    window.localStorage.setItem("frontman-theme", nextLight ? "light" : "dark");
  }

  const activeLabel = navigation.find((item) => item.href === pathname)?.label ?? "Project workspace";

  return (
    <div className={`app-frame ${collapsed ? "sidebar-collapsed" : ""}`}>
      {mobileOpen && <button className="mobile-scrim" aria-label="Close navigation" onClick={() => setMobileOpen(false)} />}
      <aside className={`sidebar ${mobileOpen ? "sidebar-mobile-open" : ""}`}>
        <div className="brand-row">
          <Link href="/" className="brand-mark" aria-label="FRONTMAN home">
            <span className="brand-glyph">F</span>
            {!collapsed && <span className="brand-word">FRONTMAN</span>}
          </Link>
          <button className="icon-button sidebar-collapse" onClick={() => setCollapsed((value) => !value)} aria-label="Toggle sidebar">
            <ChevronLeft size={16} />
          </button>
          <button className="icon-button mobile-close" onClick={() => setMobileOpen(false)} aria-label="Close sidebar">
            <X size={18} />
          </button>
        </div>

        {!collapsed && (
          <div className="workspace-switcher">
            <span className="workspace-avatar">L</span>
            <span className="workspace-copy"><strong>Local workspace</strong><small>Single-user control plane</small></span>
            <ChevronDown size={15} aria-hidden="true" />
          </div>
        )}

        <div className="nav-label">WORKSPACE</div>
        <nav className="primary-nav" aria-label="Primary navigation">
          {navigation.map(({ label, href, icon: Icon }) => {
            const active = href === "/" ? pathname === href : pathname.startsWith(href);
            return (
              <Link
                key={href}
                href={href}
                className={`nav-link ${active ? "nav-link-active" : ""}`}
                title={collapsed ? label : undefined}
                onClick={() => setMobileOpen(false)}
              >
                <Icon size={18} strokeWidth={1.8} />
                {!collapsed && <span>{label}</span>}
                {label === "Approvals" && !collapsed && (overview.data?.totals.pending_approvals ?? 0) > 0 && (
                  <span className="nav-count">{overview.data?.totals.pending_approvals}</span>
                )}
              </Link>
            );
          })}
        </nav>

        {!collapsed && (
          <div className="sidebar-note">
            <div className="sidebar-note-icon"><Activity size={16} /></div>
            <div><strong>Factory API</strong><span className={health.isSuccess ? "api-online" : "api-offline"}>{health.isSuccess ? "Connected" : "Not connected"}</span></div>
            <span className={`status-dot ${health.isSuccess ? "dot-green" : "dot-muted"}`} />
          </div>
        )}

        <div className="sidebar-bottom">
          <button className="nav-link quiet-link" onClick={toggleTheme} title="Switch theme">
            {light ? <Moon size={18} strokeWidth={1.8} /> : <Sun size={18} strokeWidth={1.8} />}
            {!collapsed && <span>{light ? "Dark theme" : "Light theme"}</span>}
          </button>
          <div className="profile-row">
            <div className="profile-avatar">L</div>
            {!collapsed && <div className="profile-copy"><strong>Local operator</strong><small>No account service configured</small></div>}
            {!collapsed && <Command size={15} className="profile-command" />}
          </div>
        </div>
      </aside>

      <div className="main-column">
        <header className="topbar">
          <div className="breadcrumb-row">
            <button className="icon-button mobile-menu" onClick={() => setMobileOpen(true)} aria-label="Open navigation"><Menu size={19} /></button>
            <span className="breadcrumb-root">Factory</span><span className="breadcrumb-slash">/</span><span className="breadcrumb-current">{activeLabel}</span>
          </div>
          <div className="topbar-actions">
            <span className={`connection-state ${health.isSuccess ? "connection-good" : "connection-bad"}`}>
              <span className="status-dot" />{health.isSuccess ? "API online" : "API offline"}
            </span>
            <span className="topbar-divider" />
            <div className="topbar-avatar" title="Local single-user instance">L</div>
          </div>
        </header>
        <main className="page-content">{children}</main>
      </div>
    </div>
  );
}
