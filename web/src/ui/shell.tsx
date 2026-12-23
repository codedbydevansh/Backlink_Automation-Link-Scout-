import { Compass, History, LayoutList, Menu as MenuIcon, Search, Settings, SquareCheck, WifiOff } from "lucide-react";
import { type ReactNode, useEffect } from "react";
import { NavLink, useLocation } from "react-router-dom";
import { cx } from "../lib/cx";
import { useOverview, useSession } from "../lib/data";
import { clockTime, count, num } from "../lib/format";
import { connection } from "../lib/live";
import { navOpen, overlay } from "../lib/store";
import { IconButton, Kbd } from "./basics";
import { Tip } from "./overlays";

const PLACES = [
  { to: "/", name: "Overview", icon: Compass },
  { to: "/sites", name: "Sites", icon: LayoutList },
  { to: "/review", name: "Review", icon: SquareCheck },
  { to: "/runs", name: "Runs", icon: History },
  { to: "/settings", name: "Settings", icon: Settings },
];

function Mark() {
  return (
    <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden className="text-text">
      <path d="M4 14V3h6.5L12.5 5.25 10.5 7.5H4" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinejoin="round" strokeLinecap="round" />
    </svg>
  );
}

function Health() {
  const { data } = useOverview();
  const online = data?.workers.filter((w) => w.online).length ?? 0;
  const offline = (data?.workers.length ?? 0) - online;
  const left = data ? Math.min(data.search.left ?? Infinity, data.search.budget_left) : null;
  const row = "flex h-7 items-center justify-between px-2 text-meta";
  return (
    <div className="border-t border-line pt-2">
      <div className={row}>
        <span className="text-text-3">Workers</span>
        <span className="flex items-center gap-1.5 text-text-2">
          {data && !data.demo && <span aria-hidden className={cx("size-1.5 rounded-full", online ? "bg-good" : "bg-text-3")} />}
          {!data ? "–" : data.demo ? "Not used" : `${online} online${offline ? `, ${offline} offline` : ""}`}
        </span>
      </div>
      <Tip text={data?.demo ? "Demo data never searches." : data?.search.configured === false ? "The search login is missing." : `Monthly budget: ${num(data?.search.budget_left ?? 0)} left. Account: ${data?.search.left == null ? "not known" : `${num(data.search.left)} left`}.`}>
        <button type="button" className={cx(row, "w-full rounded-control")}>
          <span className="text-text-3">Searches left</span>
          <span className="text-text-2">{data?.demo ? "Not used" : data?.search.configured === false ? "Login missing" : left == null ? "–" : num(left)}</span>
        </button>
      </Tip>
    </div>
  );
}

function Sidebar() {
  const { data } = useOverview();
  const { data: session } = useSession();
  const open = navOpen.use();
  const { pathname } = useLocation();
  useEffect(() => navOpen.set(false), [pathname]);
  return (
    <>
      {open && <button type="button" aria-label="Close menu" className="fade-in fixed inset-0 z-30 bg-scrim md:hidden" onClick={() => navOpen.set(false)} />}
      <aside
        className={cx(
          "w-58 shrink-0 flex-col bg-bg px-2 pt-3 pb-2",
          "max-md:fixed max-md:inset-y-0 max-md:left-0 max-md:z-30 max-md:border-r max-md:border-line",
          open ? "flex" : "hidden md:flex",
        )}
      >
        <div className="mb-3 flex h-7 items-center gap-2 px-2">
          <Mark />
          <span className="font-semibold text-text">Waypost</span>
          {session?.demo && <span className="ml-auto rounded-[4px] border border-line-strong px-1.5 text-meta text-text-2">Demo data</span>}
        </div>
        <button
          type="button"
          onClick={() => overlay.set("commands")}
          className="press mb-3 flex h-7 items-center gap-2 rounded-control border border-line px-2 text-text-3 hover:bg-hover hover:text-text-2"
        >
          <Search size={13} aria-hidden />
          <span className="flex-1 text-left">Search or command</span>
          <Kbd>Ctrl K</Kbd>
        </button>
        <nav aria-label="Main" className="flex flex-1 flex-col gap-0.5">
          {PLACES.map(({ to, name, icon: Icon }) => (
            <NavLink
              key={to}
              to={to}
              end={to === "/"}
              className={({ isActive }) =>
                cx("press flex h-7 items-center gap-2 rounded-control px-2 font-medium", isActive ? "bg-selected text-text" : "text-text-3 hover:bg-hover hover:text-text-2")
              }
            >
              <Icon size={15} aria-hidden />
              <span className="flex-1">{name}</span>
              {to === "/review" && !!data?.review && (
                <span className="text-meta text-text-3" aria-label={`${count(data.review, "site")} to review`}>{num(data.review)}</span>
              )}
            </NavLink>
          ))}
        </nav>
        <Health />
      </aside>
    </>
  );
}

function ConnectionLost() {
  const { state, at: heard } = connection.use();
  const { dataUpdatedAt } = useOverview();
  if (state !== "lost") return null;
  const at = heard ?? (dataUpdatedAt || null); // never connected, but the page itself was loaded
  return (
    <div role="status" className="flex min-h-8 shrink-0 items-center gap-2 border-b border-line bg-hover px-4 py-1 text-text-2">
      <WifiOff size={13} aria-hidden className="shrink-0 text-warn" />
      <span>
        Connection lost. {at ? `This is the state from ${clockTime(at)}.` : "No data yet."} Reconnecting…
      </span>
    </div>
  );
}

export function Shell({ children }: { children: ReactNode }) {
  return (
    <div className="flex h-full">
      <a href="#main" className="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-60 focus:rounded-control focus:bg-popover focus:px-3 focus:py-1.5 focus:text-text">
        Skip to content
      </a>
      <Sidebar />
      <main id="main" tabIndex={-1} className="flex min-w-0 flex-1 flex-col overflow-hidden bg-panel outline-none md:my-2 md:mr-2 md:rounded-panel md:border md:border-line">
        <ConnectionLost />
        <div className="relative min-h-0 flex-1">{children}</div>
      </main>
    </div>
  );
}

/** The top line of every screen: title on the left, actions on the right. */
export function Header({ title, aside, children, back }: { title: ReactNode; aside?: ReactNode; children?: ReactNode; back?: ReactNode }) {
  return (
    <header className="flex min-h-13 shrink-0 flex-wrap items-center gap-x-3 gap-y-2 px-4 py-2 md:px-6">
      <IconButton label="Open menu" tip={false} className="-ml-1 md:hidden" onClick={() => navOpen.set(true)}><MenuIcon size={16} /></IconButton>
      {back}
      <h1 className="min-w-0 truncate text-title font-semibold">{title}</h1>
      {aside}
      <div className="ml-auto flex flex-wrap items-center gap-2">{children}</div>
    </header>
  );
}
