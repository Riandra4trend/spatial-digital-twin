import { Check, ChevronDown, LayoutGrid, LogOut, Menu, Monitor, Moon, ShieldCheck, Sparkles, Sun, X, type LucideIcon } from "lucide-react";
import { useCallback, useEffect, useRef, useState, type MouseEvent, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { Link, useLocation } from "react-router-dom";

import { useAuth } from "../store/auth";
import { useTheme, type ThemeMode } from "../theme/theme";
import { Logo } from "./brand";
import { IconButton, Popover, Segmented } from "./ui";

interface NavItem {
  to: string;
  label: string;
  icon: LucideIcon;
  match: (path: string) => boolean;
}

const THEME_ICON: Record<ThemeMode, LucideIcon> = { light: Sun, dark: Moon, system: Monitor };
const THEME_LABEL: Record<ThemeMode, string> = { light: "Light", dark: "Dark", system: "System" };
const THEME_OPTIONS = (["light", "dark", "system"] as const).map((id) => {
  const Icon = THEME_ICON[id];
  return { id, title: `${THEME_LABEL[id]} theme`, icon: <Icon />, label: THEME_LABEL[id] };
});

/** "Ayu Admin" → "AA"; falls back to the e-mail's first letter. */
export function initials(name?: string | null, email?: string | null): string {
  const words = (name || "").trim().split(/\s+/).filter(Boolean);
  if (words.length) return (words[0][0] + (words.length > 1 ? words[words.length - 1][0] : "")).toUpperCase();
  return (email || "?")[0].toUpperCase();
}

function useNavItems(): NavItem[] {
  const can = useAuth((s) => s.can);
  const items: NavItem[] = [
    { to: "/", label: "Spaces", icon: LayoutGrid, match: (p) => p === "/" || /^\/(spaces|options|twins|scans)(\/|$)/.test(p) },
    { to: "/samples", label: "Samples", icon: Sparkles, match: (p) => p.startsWith("/samples") },
  ];
  if (can("audit:view")) items.push({ to: "/admin", label: "Admin", icon: ShieldCheck, match: (p) => p.startsWith("/admin") });
  return items;
}

function NavLinks({ className, onNavigate }: { className: string; onNavigate?: () => void }) {
  const { pathname } = useLocation();
  const items = useNavItems();
  return (
    <nav className={className} aria-label="Main">
      {items.map(({ to, label, icon: Icon, match }) => {
        const active = match(pathname);
        return (
          <Link key={to} to={to} className={active ? "active" : undefined} aria-current={active ? "page" : undefined} onClick={onNavigate}>
            <Icon />{label}
          </Link>
        );
      })}
    </nav>
  );
}

function ThemeSwitch() {
  const { mode, setMode } = useTheme();
  return <Segmented label="Theme" value={mode} onChange={setMode} options={THEME_OPTIONS} />;
}

function ThemeMenu() {
  const { mode, resolved, setMode } = useTheme();
  const Icon = mode === "system" ? Monitor : resolved === "dark" ? Moon : Sun;
  return (
    <Popover role="menu" label="Theme" align="end" trigger={
      <button type="button" className="btn icon ghost theme-btn" aria-label={`Theme: ${THEME_LABEL[mode]}`} title="Theme"><Icon /></button>
    }>
      {(close) => (
        <div className="menu">
          <div className="menu-label">Theme</div>
          {(["light", "dark", "system"] as const).map((m) => {
            const ItemIcon = THEME_ICON[m];
            return (
              <button key={m} type="button" role="menuitemradio" aria-checked={mode === m} className="menu-item" onClick={() => { setMode(m); close(); }}>
                <ItemIcon />{THEME_LABEL[m]}{mode === m && <Check className="menu-check" />}
              </button>
            );
          })}
        </div>
      )}
    </Popover>
  );
}

function UserMenu() {
  const { user, logout } = useAuth();
  if (!user) return null;
  return (
    <Popover role="dialog" label="Account" align="end" className="user-pop" trigger={
      <button type="button" className="user-chip" aria-label={`Account: ${user.name}`}>
        <span className="avatar" aria-hidden="true">{initials(user.name, user.email)}</span>
        <span className="user-meta"><b>{user.name}</b><span>{user.role}</span></span>
        <ChevronDown />
      </button>
    }>
      <div className="menu" style={{ minWidth: 250 }}>
        <div className="user-card">
          <span className="avatar lg" aria-hidden="true">{initials(user.name, user.email)}</span>
          <span className="user-card-text"><b>{user.name}</b><span>{user.email}</span><span className="badge info" style={{ alignSelf: "flex-start", marginTop: 4, textTransform: "capitalize" }}>{user.role}</span></span>
        </div>
        <div className="menu-sep" />
        <div className="menu-row">Theme<ThemeSwitch /></div>
        <div className="menu-sep" />
        <button type="button" className="menu-item" onClick={() => logout()}><LogOut />Sign out</button>
      </div>
    </Popover>
  );
}

function Drawer({ onClose }: { onClose: () => void }) {
  const { user, logout } = useAuth();
  const panel = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    panel.current?.querySelector<HTMLElement>("a, button")?.focus({ preventScroll: true });
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    const prev = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      window.removeEventListener("keydown", onKey);
      document.body.style.overflow = prev;
      if (opener?.isConnected) opener.focus({ preventScroll: true });
    };
  }, [onClose]);
  return createPortal(
    <>
      <div className="drawer-bg" onClick={onClose} />
      <div ref={panel} className="drawer" role="dialog" aria-modal="true" aria-label="Menu">
        <div className="drawer-head">
          <Link to="/" className="brand" onClick={onClose}><Logo /></Link>
          <IconButton icon={<X />} label="Close menu" variant="ghost" onClick={onClose} />
        </div>
        <NavLinks className="drawer-nav" onNavigate={onClose} />
        <div className="drawer-foot">
          <div className="menu-row" style={{ padding: 0 }}>Theme<ThemeSwitch /></div>
          {user && (
            <div className="user-card" style={{ padding: 0 }}>
              <span className="avatar lg" aria-hidden="true">{initials(user.name, user.email)}</span>
              <span className="user-card-text grow"><b>{user.name}</b><span>{user.email} · {user.role}</span></span>
            </div>
          )}
          <button type="button" className="btn" onClick={() => logout()}><LogOut />Sign out</button>
        </div>
      </div>
    </>,
    document.body,
  );
}

/**
 * The signed-in app frame: a sticky glass top bar (logo, Spaces · Samples · Admin, theme menu, account menu) and
 * the page below it. Below 760 px the nav, theme and account move into a drawer behind a hamburger button.
 */
export function AppShell({ children }: { children: ReactNode }) {
  const [drawer, setDrawer] = useState(false);
  const closeDrawer = useCallback(() => setDrawer(false), []);
  const { pathname } = useLocation();
  useEffect(() => setDrawer(false), [pathname]);
  const skip = (e: MouseEvent<HTMLAnchorElement>) => {
    e.preventDefault();
    document.getElementById("main")?.focus();
  };
  return (
    <div className="app">
      <a href="#main" className="skip-link" onClick={skip}>Skip to content</a>
      <header className="topbar">
        <div className="topbar-inner">
          <Link to="/" className="brand" aria-label="Spatial Twin home"><Logo /></Link>
          <NavLinks className="topnav" />
          <span className="spacer" />
          <ThemeMenu />
          <UserMenu />
          <IconButton icon={<Menu />} label="Open menu" variant="ghost" className="menu-btn" onClick={() => setDrawer(true)} />
        </div>
      </header>
      {drawer && <Drawer onClose={closeDrawer} />}
      <main id="main" className="app-main" tabIndex={-1}>{children}</main>
    </div>
  );
}
