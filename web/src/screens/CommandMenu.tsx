import { useQuery } from "@tanstack/react-query";
import * as RDialog from "@radix-ui/react-dialog";
import { Command } from "cmdk";
import { Bookmark, Compass, Globe, History, Keyboard, LayoutList, LogOut, Pause, Play, Settings, SquareCheck, Store, SunMoon } from "lucide-react";
import { type ReactNode, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { http, ok } from "../api/client";
import { useLogout, useOverview, useRunAction, useSession, useViews } from "../lib/data";
import { BUILT_IN_VIEWS } from "../lib/filters";
import { SHORTCUTS } from "../lib/keys";
import { overlay } from "../lib/store";
import { setTheme, theme, THEMES, type Theme } from "../lib/theme";
import { Kbd } from "../ui/basics";
import { Dialog } from "../ui/overlays";
import { LabelBadge } from "../ui/status";

function Item({ icon, children, onSelect, value }: { icon: ReactNode; children: ReactNode; onSelect: () => void; value: string }) {
  return (
    <Command.Item value={value} onSelect={onSelect} className="flex h-9 items-center gap-2.5 rounded-control px-2.5 text-text-2 data-[selected=true]:bg-selection data-[selected=true]:text-text">
      <span className="text-text-3">{icon}</span>
      {children}
    </Command.Item>
  );
}

function Commands({ close }: { close: () => void }) {
  const navigate = useNavigate();
  const [text, setText] = useState("");
  const [q, setQ] = useState("");
  useEffect(() => {
    const wait = setTimeout(() => setQ(text.trim()), 120);
    return () => clearTimeout(wait);
  }, [text]);
  const { data: overview } = useOverview();
  const { data: views } = useViews();
  const action = useRunAction();
  const { data: session } = useSession();
  const logout = useLogout();
  const sites = useQuery({
    queryKey: ["sites", "command", q],
    queryFn: () => ok(http.GET("/api/sites", { params: { query: { q, limit: 8, sort: "confidence" } } })),
    enabled: q.length > 1,
  });
  const go = (to: string) => () => { close(); void navigate(to); };
  const run = overview?.run;
  const icon = { size: 14, "aria-hidden": true } as const;
  const heading = "px-1 [&_[cmdk-group-heading]]:px-2.5 [&_[cmdk-group-heading]]:py-1.5 [&_[cmdk-group-heading]]:text-meta [&_[cmdk-group-heading]]:text-text-3";
  return (
    <Command label="Search and commands" loop>
      <Command.Input value={text} onValueChange={setText} placeholder="Search sites, or type a command" className="h-11 w-full border-b border-line bg-transparent px-4 text-[14px] text-text outline-none focus-visible:outline-none" />
      <Command.List className="max-h-[min(400px,60vh)] overflow-y-auto py-1.5">
        <Command.Empty className="px-4 py-8 text-center text-text-3">{sites.isFetching ? "Searching…" : "Nothing found."}</Command.Empty>
        <Command.Group heading="Actions" className={heading}>
          {!overview?.active && <Item value="Start run" icon={<Play {...icon} />} onSelect={() => overlay.set("start")}>Start run</Item>}
          {run?.can_pause && <Item value="Pause run" icon={<Pause {...icon} />} onSelect={() => { close(); action.mutate({ id: run.run_id, action: "pause" }); }}>Pause run</Item>}
          {run?.can_resume && <Item value="Resume run" icon={<Play {...icon} />} onSelect={() => { close(); action.mutate({ id: run.run_id, action: "resume" }); }}>Resume run</Item>}
          {overview?.active && run && <Item value="Open current run" icon={<History {...icon} />} onSelect={go(`/runs/${run.run_id}`)}>Open current run</Item>}
        </Command.Group>
        {q.length > 1 && !!sites.data?.rows.length && (
          <Command.Group heading="Sites" className={heading}>
            {sites.data.rows.map((s) => (
              // the text typed is part of the value, so matches of the server always stay visible
              <Item key={s.id} value={`${s.domain} ${text}`} icon={<Globe {...icon} />} onSelect={go(`/sites?q=${encodeURIComponent(s.domain)}&site=${s.id}`)}>
                <span className="min-w-0 flex-1 truncate">{s.domain}</span>
                <span className="text-meta"><LabelBadge label={s.label} /></span>
              </Item>
            ))}
          </Command.Group>
        )}
        <Command.Group heading="Go to" className={heading}>
          <Item value="Overview" icon={<Compass {...icon} />} onSelect={go("/")}>Overview</Item>
          <Item value="Sites" icon={<LayoutList {...icon} />} onSelect={go("/sites")}>Sites</Item>
          <Item value="Marketplace" icon={<Store {...icon} />} onSelect={go("/marketplace")}>Marketplace</Item>
          <Item value="Review" icon={<SquareCheck {...icon} />} onSelect={go("/review")}>Review</Item>
          <Item value="Runs" icon={<History {...icon} />} onSelect={go("/runs")}>Runs</Item>
          <Item value="Settings" icon={<Settings {...icon} />} onSelect={go("/settings")}>Settings</Item>
          <Item value="Keyboard shortcuts" icon={<Keyboard {...icon} />} onSelect={() => overlay.set("shortcuts")}>Keyboard shortcuts</Item>
          {session?.login_required && <Item value="Sign out" icon={<LogOut {...icon} />} onSelect={() => { close(); logout.mutate(); }}>Sign out</Item>}
        </Command.Group>
        <Command.Group heading="Theme" className={heading}>
          {(Object.keys(THEMES) as Theme[]).filter((t) => t !== theme.get()).map((t) => (
            <Item key={t} value={`Theme ${THEMES[t]} mode`} icon={<SunMoon {...icon} />} onSelect={() => { setTheme(t); close(); }}>Theme: {THEMES[t]}</Item>
          ))}
        </Command.Group>
        <Command.Group heading="Views" className={heading}>
          {[...BUILT_IN_VIEWS, ...(views ?? [])].map((v) => (
            <Item key={v.name} value={`View ${v.name}`} icon={<Bookmark {...icon} />} onSelect={go(`/sites?${v.query}`)}>{v.name}</Item>
          ))}
        </Command.Group>
      </Command.List>
    </Command>
  );
}

export function CommandMenu() {
  const open = overlay.use() === "commands";
  const close = () => overlay.set(null);
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && !event.shiftKey && !event.altKey && event.key.toLowerCase() === "k") {
        event.preventDefault();
        overlay.set(overlay.get() === "commands" ? null : "commands");
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
  return (
    <RDialog.Root open={open} onOpenChange={(o) => !o && close()}>
      <RDialog.Portal>
        <RDialog.Overlay className="fade-in fixed inset-0 z-40 bg-scrim" />
        <RDialog.Content aria-describedby="" className="fixed top-[14vh] left-1/2 z-50 w-[min(560px,calc(100vw-24px))] -translate-x-1/2 overflow-hidden rounded-dialog border border-line-strong bg-popover shadow-pop">
          <RDialog.Title className="sr-only">Search and commands</RDialog.Title>
          <Commands close={close} />
        </RDialog.Content>
      </RDialog.Portal>
    </RDialog.Root>
  );
}

export function ShortcutList() {
  return (
    <Dialog open={overlay.use() === "shortcuts"} onClose={() => overlay.set(null)} title="Keyboard shortcuts" width={460}>
      <div className="grid gap-x-8 gap-y-5 sm:grid-cols-2">
        {SHORTCUTS.map(([group, keys]) => (
          <section key={group} aria-label={group}>
            <h3 className="mb-1 text-meta text-text-3">{group}</h3>
            <dl>{keys.map(([key, what]) => <div key={key} className="flex h-7 items-center justify-between"><dt className="text-text">{what}</dt><dd className="flex gap-1">{key.split(" ").map((k) => <Kbd key={k}>{k}</Kbd>)}</dd></div>)}</dl>
          </section>
        ))}
      </div>
    </Dialog>
  );
}
