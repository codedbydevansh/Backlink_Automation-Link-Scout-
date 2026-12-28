import { type UseQueryResult, useQueries } from "@tanstack/react-query";
import { type ColumnDef, flexRender, getCoreRowModel, useReactTable, type VisibilityState } from "@tanstack/react-table";
import { useVirtualizer } from "@tanstack/react-virtual";
import { ArrowDown, ArrowUp, Bookmark, Columns3, Download, FileText, Filter, Mail, Search, Trash2 } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { type BulkIn, http, ok, type Selection, type SiteRow } from "../api/client";
import { cx } from "../lib/cx";
import { useBulk, useExport, useFacets, useRefresh, useViews } from "../lib/data";
import { BUILT_IN_VIEWS, chips, facetValues, FILTER_NAMES, filterQuery, HAS, type ListKey, readFilter, valueName } from "../lib/filters";
import { ago, count, fullDate, num, short } from "../lib/format";
import { onControl, useKeys } from "../lib/keys";
import { Button, Chip, Field, fieldClass, Input } from "../ui/basics";
import { Checkbox, Dialog, Menu, MenuCheck, MenuItem, MenuLine, MenuTitle, SubMenu } from "../ui/overlays";
import { Header } from "../ui/shell";
import { Empty, Failure, Skeleton } from "../ui/states";
import { LabelBadge, SiteStatus } from "../ui/status";
import { toast } from "../ui/toasts";
import { SitePanel } from "./SitePanel";

const CHUNK = 200;
const ROW = 36;
const quiet = (text: string) => <span className="truncate text-text-3">{text}</span>;

type Meta = { width: number; grow: number; drop: number; sort?: boolean };
/** `drop`: when there is no room, the highest number leaves first. 0 always stays. */
const columns: (ColumnDef<SiteRow> & { id: string; header: string; meta: Meta })[] = [
  { id: "domain", header: "Domain", meta: { width: 190, grow: 3, drop: 0 }, cell: ({ row: { original: s } }) => <span className="truncate font-medium text-text">{s.domain}</span> },
  { id: "niche", header: "Niche", meta: { width: 130, grow: 1.5, drop: 4 }, cell: ({ row: { original: s } }) => quiet(s.niche ?? "No niche") },
  { id: "label", header: "Label", meta: { width: 128, grow: 1, drop: 0 }, cell: ({ row: { original: s } }) => <LabelBadge label={s.label} byHand={s.manual} /> },
  { id: "confidence", header: "Confidence", meta: { width: 96, grow: 0, drop: 2 }, cell: ({ row: { original: s } }) => (s.confidence === null ? null : <span className={s.needs_review ? "text-warn" : "text-text-2"}>{Math.round(s.confidence * 100)}%{s.needs_review && <span className="sr-only"> doubtful</span>}</span>) },
  { id: "pricing", header: "Pricing", meta: { width: 100, grow: 0.6, drop: 6 }, cell: ({ row: { original: s } }) => (s.pricing && s.pricing !== "not_stated" ? <span className="truncate text-text-2">{valueName("pricing", s.pricing)}</span> : quiet(s.pricing ? "Not stated" : "–")) },
  {
    id: "contacts", header: "Contact", meta: { width: 126, grow: 0.6, drop: 3, sort: false },
    cell: ({ row: { original: s } }) => s.contacts.length === 0 ? quiet("–") : (
      <span className="flex items-center gap-2 text-text-2">
        {s.contacts.includes("email") && <span className="flex items-center gap-1"><Mail size={12} aria-hidden className="text-text-3" />Email</span>}
        {s.contacts.includes("form") && <span className="flex items-center gap-1"><FileText size={12} aria-hidden className="text-text-3" />Form</span>}
      </span>
    ),
  },
  { id: "link_rank", header: "Link rank", meta: { width: 88, grow: 0.3, drop: 8 }, cell: ({ row: { original: s } }) => (s.link_rank === null ? quiet("–") : <span className="text-text-2">{s.link_rank}</span>) },
  { id: "traffic", header: "Traffic", meta: { width: 84, grow: 0.3, drop: 7 }, cell: ({ row: { original: s } }) => (s.traffic === null ? quiet("–") : <span title={num(s.traffic)} className="text-text-2">{short(s.traffic)}</span>) },
  { id: "spam_score", header: "Spam", meta: { width: 74, grow: 0.3, drop: 9 }, cell: ({ row: { original: s } }) => (s.spam_score === null ? quiet("–") : <span className="text-text-2">{s.spam_score}%</span>) },
  { id: "last_crawled", header: "Last crawled", meta: { width: 112, grow: 0.4, drop: 10 }, cell: ({ row: { original: s } }) => <span title={s.last_crawled ? fullDate(s.last_crawled) : undefined} className="truncate text-text-3">{ago(s.last_crawled)}</span> },
  { id: "status", header: "Status", meta: { width: 96, grow: 0.4, drop: 5 }, cell: ({ row: { original: s } }) => <SiteStatus status={s.status} /> },
];
const COLUMNS_KEY = "waypost.columns";
const saved = (): VisibilityState => {
  try {
    return JSON.parse(localStorage.getItem(COLUMNS_KEY) ?? "{}") as VisibilityState;
  } catch {
    return {};
  }
};

type Page = { total: number; offset: number; rows: SiteRow[] };
/** One value for all loaded pages. Outside the component: it only changes when a page does,
    otherwise the table would see new rows, and draw itself again, forever. */
const joinPages = (pages: UseQueryResult<Page>[]) => {
  const rows = new Map<number, SiteRow>();
  for (const { data } of pages) data?.rows.forEach((row, n) => rows.set(data.offset + n, row));
  return {
    rows,
    total: pages.find((p) => p.data)?.data?.total,
    error: pages.find((p) => p.error && !p.data)?.error ?? null,
    retry: () => pages.forEach((p) => void p.refetch()),
  };
};

/** Width of an element, for hiding columns that do not fit. */
function useWidth() {
  const [width, setWidth] = useState(1000);
  const ref = useCallback((el: HTMLElement | null) => {
    if (!el) return;
    const watch = new ResizeObserver(([e]) => e && setWidth(e.contentRect.width));
    watch.observe(el);
    return () => watch.disconnect();
  }, []);
  return [ref, width] as const;
}

function fitting(visible: VisibilityState, room: number) {
  let shown = columns.filter((c) => visible[c.id] !== false);
  const needed = () => 44 + shown.reduce((sum, c) => sum + (c.id === "domain" ? 250 : c.meta.width), 0);
  while (needed() > room) {
    const next = Math.max(...shown.map((c) => c.meta.drop));
    if (!next) break;
    shown = shown.filter((c) => c.meta.drop !== next);
  }
  return shown.map((c) => c.id);
}

export function Sites() {
  const [params, setParams] = useSearchParams();
  const filter = useMemo(() => readFilter(params), [params]);
  const sort = params.get("sort") ?? "confidence";
  const order = params.get("order") === "asc" ? "asc" : "desc";
  const openId = Number(params.get("site")) || null;

  /* --------------------------------------------------------------- the address */
  const update = useCallback(
    (changes: Record<string, string | string[] | null>) =>
      setParams((old) => {
        const next = new URLSearchParams(old);
        for (const [key, value] of Object.entries(changes)) {
          next.delete(key);
          for (const v of value === null ? [] : [value].flat()) next.append(key, v);
        }
        return next;
      }, { replace: true }),
    [setParams],
  );
  const [text, setText] = useState(filter.q ?? "");
  useEffect(() => setText(filter.q ?? ""), [filter.q]);
  useEffect(() => {
    if (text === (filter.q ?? "")) return;
    const wait = setTimeout(() => update({ q: text || null }), 120);
    return () => clearTimeout(wait);
  }, [text, filter.q, update]);
  const toggle = (key: ListKey, value: string, on: boolean) => {
    const now = (filter[key] ?? []) as string[];
    update({ [key]: on ? [...now, value] : now.filter((v) => v !== value) });
  };
  const goTo = (query: string) => {
    const next = new URLSearchParams(query);
    setParams(next);
  };

  /* ------------------------------------------------------------------ the rows */
  const query = useMemo(() => filterQuery(filter), [filter]);
  const key = JSON.stringify([query, sort, order]);
  const scroller = useRef<HTMLDivElement>(null);
  const [measure, width] = useWidth();
  const [length, setLength] = useState(0);
  const virtual = useVirtualizer({
    count: length,
    getScrollElement: () => scroller.current,
    estimateSize: () => ROW,
    overscan: 12,
  });
  const items = virtual.getVirtualItems();
  const firstChunk = Math.floor((items[0]?.index ?? 0) / CHUNK);
  const lastChunk = Math.floor((items.at(-1)?.index ?? 0) / CHUNK);
  const wanted = Array.from({ length: lastChunk - firstChunk + 1 }, (_, i) => (firstChunk + i) * CHUNK);
  const loaded = useQueries({
    combine: joinPages,
    queries: wanted.map((offset) => ({
      queryKey: ["sites", key, offset],
      queryFn: ({ signal }: { signal: AbortSignal }) =>
        ok(http.GET("/api/sites", { signal, params: { query: { ...query, sort, order, limit: CHUNK, offset } as object } })),
      staleTime: 5_000,
    })),
  });
  // While nothing of the visible part is there yet: after a jump, the list keeps its length;
  // after a new filter, the old rows stay until the new ones arrive.
  const last = useRef<{ key: string; rows: Map<number, SiteRow>; total: number } | null>(null);
  const { error, retry } = loaded;
  const waiting = loaded.total === undefined && !error ? last.current : null;
  const total = loaded.total ?? waiting?.total;
  const rows = waiting && waiting.key !== key ? waiting.rows : loaded.rows;
  useEffect(() => {
    if (loaded.total !== undefined) last.current = { key, rows: loaded.rows, total: loaded.total };
  }, [key, loaded]);
  useEffect(() => {
    if (total !== undefined) setLength(total);
  }, [total]);

  const base = firstChunk * CHUNK;

  /* --------------------------------------------------------- current row, choice */
  const [active, setActive] = useState(0);
  const [byKey, setByKey] = useState(false);
  const [all, setAll] = useState(false); // everything the filter matches ...
  const [picked, setPicked] = useState<Map<number, string>>(new Map()); // ... without these; or only these
  const anchor = useRef(0);
  const shape = JSON.stringify(query);
  useEffect(() => {
    setPicked(new Map());
    setAll(false);
  }, [shape]);
  useEffect(() => {
    setActive(0);
    scroller.current?.scrollTo({ top: 0 });
  }, [key]);

  const chosen = all ? (total ?? 0) - picked.size : picked.size;
  const isChosen = (id: number) => all !== picked.has(id);
  const choose = (from: number, to: number, on: boolean) =>
    setPicked((old) => {
      const next = new Map(old);
      for (let i = Math.min(from, to); i <= Math.max(from, to); i++) {
        const r = rows.get(i);
        if (!r) continue;
        if (on !== all) next.set(r.id, r.domain);
        else next.delete(r.id);
      }
      return next;
    });
  const clear = () => {
    setPicked(new Map());
    setAll(false);
  };
  const selection: Selection = all || chosen === 0
    ? { filter: readFilter(new URLSearchParams(params)), without: all ? [...picked.keys()] : [] }
    : { ids: [...picked.keys()], without: [] };

  const open = (index: number, focus: boolean) => {
    const r = rows.get(index);
    if (!r) return;
    setActive(index);
    setByKey(focus);
    update({ site: String(r.id) });
  };
  const close = useCallback(() => {
    update({ site: null });
    scroller.current?.focus();
  }, [update]);
  const move = (step: number) => {
    const next = Math.min(Math.max(active + step, 0), (total ?? 1) - 1);
    setActive(next);
    virtual.scrollToIndex(next, { align: "auto" });
    const r = rows.get(next);
    if (openId && r) update({ site: String(r.id) });
  };
  const visibleRows = Math.max(1, Math.floor((scroller.current?.clientHeight ?? 400) / ROW) - 2);
  useKeys({
    j: () => move(1), k: () => move(-1), ArrowDown: () => move(1), ArrowUp: () => move(-1),
    PageDown: () => move(visibleRows), PageUp: () => move(-visibleRows),
    Home: () => move(-(total ?? 0)), End: () => move(total ?? 0),
    Enter: (e) => (onControl(e) ? (e.target as HTMLElement).click() : open(active, true)),
    x: () => { const r = rows.get(active); if (r) { choose(active, active, !isChosen(r.id)); anchor.current = active; } },
    Escape: () => (openId ? close() : clear()),
    "/": () => document.getElementById("site-search")?.focus(),
  });

  /* --------------------------------------------------------------------- table */
  const [visible, setVisible] = useState<VisibilityState>(saved);
  const show = (id: string, on: boolean) => {
    const next = { ...visible, [id]: on };
    setVisible(next);
    localStorage.setItem(COLUMNS_KEY, JSON.stringify(next));
  };
  const fit = useMemo(() => fitting(visible, width), [visible, width]);
  const windowRows = useMemo(() => {
    const out: SiteRow[] = [];
    for (let i = base; rows.has(i); i++) out.push(rows.get(i) as SiteRow);
    return out;
  }, [rows, base]);
  const table = useReactTable({
    data: windowRows,
    columns,
    getRowId: (r) => String(r.id),
    getCoreRowModel: getCoreRowModel(),
    manualSorting: true,
    autoResetAll: false,
    state: { columnVisibility: Object.fromEntries(columns.map((c) => [c.id, fit.includes(c.id)])) },
  });
  const model = table.getRowModel().rows;
  const grid = {
    gridTemplateColumns: `44px ${columns.filter((c) => fit.includes(c.id)).map((c) => `minmax(${c.meta.width}px, ${c.meta.grow || 0.001}fr)`).join(" ")}`,
  };

  /* ------------------------------------------------------------------- actions */
  const facets = useFacets();
  const views = useViews();
  const refresh = useRefresh();
  const bulk = useBulk();
  const exportCsv = useExport();
  const [asking, setAsking] = useState<null | BulkIn["action"] | "view">(null);
  const [answer, setAnswer] = useState("");
  const act = (action: BulkIn["action"], niche?: string) =>
    bulk.mutate({ action, selection, niche: niche ?? null }, { onSuccess: () => { clear(); setAsking(null); } });
  const ask = (action: BulkIn["action"]) => {
    setAnswer("");
    if (action === "set_niche" || all || chosen > 20) setAsking(action);
    else act(action);
  };
  const saveView = async () => {
    try {
      await ok(http.POST("/api/views", { body: { name: answer.trim(), query: new URLSearchParams(Object.entries({ ...query, sort, order }).flatMap(([k, v]) => [v].flat().map((x) => [k, x] as [string, string]))).toString() } }));
      toast.done("View saved");
      setAsking(null);
      await refresh();
    } catch (error) {
      toast.failed(error);
    }
  };
  const active_chips = chips(filter);
  const filtered = active_chips.length > 0 || Boolean(filter.q);

  return (
    <div className="flex h-full">
      <div className="flex min-w-0 flex-1 flex-col">
        <Header title="Sites" aside={total !== undefined && <span className="text-text-3">{num(total)}</span>}>
          <div className="relative max-sm:w-full">
            <Search size={13} aria-hidden className="pointer-events-none absolute top-2.5 left-2.5 text-text-3" />
            <Input
              id="site-search" type="search" aria-label="Search sites" placeholder="Search domain or name"
              value={text} onChange={(e) => setText(e.target.value)}
              onKeyDown={(e) => { if (e.key === "Escape" || e.key === "Enter") { e.currentTarget.blur(); scroller.current?.focus(); e.preventDefault(); } }}
              className="w-full pl-7.5 sm:w-52 [&::-webkit-search-cancel-button]:hidden"
            />
          </div>
          <Menu align="end" trigger={<Button icon={<Bookmark size={13} />}>Views</Button>}>
            {BUILT_IN_VIEWS.map((v) => <MenuItem key={v.name} onSelect={() => goTo(v.query)}>{v.name}</MenuItem>)}
            {!!views.data?.length && <><MenuLine /><MenuTitle>Saved</MenuTitle></>}
            {views.data?.map((v) => (
              <SubMenu key={v.id} label={v.name}>
                <MenuItem onSelect={() => goTo(v.query)}>Open</MenuItem>
                <MenuItem danger icon={<Trash2 size={13} />} onSelect={() => void ok(http.DELETE("/api/views/{view_id}", { params: { path: { view_id: v.id } } })).then(() => { toast.done("View deleted"); void refresh(); }, toast.failed)}>Delete</MenuItem>
              </SubMenu>
            ))}
            <MenuLine />
            <MenuItem onSelect={() => { setAnswer(""); setAsking("view"); }}>Save this view</MenuItem>
          </Menu>
          <Menu align="end" trigger={<Button aria-label="Columns" icon={<Columns3 size={13} />} />}>
            <MenuTitle>Columns</MenuTitle>
            {columns.slice(1).map((c) => <MenuCheck key={c.id} checked={visible[c.id] !== false} onChange={(on) => show(c.id, on)}>{c.header}</MenuCheck>)}
          </Menu>
          <Button icon={<Download size={13} />} busy={exportCsv.isPending} disabled={!total} onClick={() => exportCsv.mutate(selection)}>
            Export {num(chosen || total || 0)}
          </Button>
        </Header>

        <div className="flex min-h-10 shrink-0 flex-wrap items-center gap-1.5 border-b border-line px-4 pb-2 md:px-6">
          {chosen > 0 ? (
            <div role="group" aria-label="Selected sites" className="flex flex-wrap items-center gap-1.5">
              <span className="mr-2 text-text" role="status">{num(chosen)} selected</span>
              <Button disabled={bulk.isPending} onClick={() => ask("recrawl")}>Re-crawl</Button>
              <Button disabled={bulk.isPending} onClick={() => ask("set_niche")}>Change niche</Button>
              <Button disabled={bulk.isPending} onClick={() => ask(filter.excluded ? "include" : "exclude")}>{filter.excluded ? "Include again" : "Exclude"}</Button>
              <Button kind="quiet" shortcut="Esc" onClick={clear}>Clear</Button>
            </div>
          ) : (
            <>
              <Menu trigger={<Button kind="quiet" className="-ml-2.5" icon={<Filter size={13} />}>Filter</Button>}>
                {(["label", "niche", "pricing", "status"] as const).map((k) => (
                  <SubMenu key={k} label={FILTER_NAMES[k] ?? k}>
                    {facetValues(facets.data, k).map(([v, n]) => <MenuCheck key={v} count={num(n)} checked={filter[k]?.includes(v) ?? false} onChange={(on) => toggle(k, v, on)}>{valueName(k, v)}</MenuCheck>)}
                    {!facetValues(facets.data, k).length && <MenuItem disabled onSelect={() => {}}>{facets.isPending ? "Loading…" : "Nothing to choose yet"}</MenuItem>}
                  </SubMenu>
                ))}
                <SubMenu label="Has">
                  {Object.entries(HAS).map(([v, name]) => <MenuCheck key={v} checked={filter.has?.includes(v as "email") ?? false} onChange={(on) => toggle("has", v, on)}>{name}</MenuCheck>)}
                </SubMenu>
                <SubMenu label="Confidence">
                  {["0.9", "0.75", "0.6"].map((v) => <MenuCheck key={v} checked={String(filter.min_confidence) === v} onChange={(on) => update({ min_confidence: on ? v : null })}>At least {Math.round(Number(v) * 100)}%</MenuCheck>)}
                </SubMenu>
                <MenuLine />
                <MenuCheck checked={filter.review ?? false} onChange={(on) => update({ review: on ? "true" : null })}>Needs a decision</MenuCheck>
                <MenuCheck checked={filter.excluded ?? false} onChange={(on) => update({ excluded: on ? "true" : null })}>Excluded sites</MenuCheck>
              </Menu>
              {active_chips.map((c) => <Chip key={c.key} name={c.name} value={c.value} onRemove={() => update({ [c.key]: null })} />)}
              {active_chips.length > 1 && <Button kind="quiet" className="h-6 text-meta" onClick={() => goTo("")}>Clear all</Button>}
            </>
          )}
        </div>

        <div
          ref={scroller} role="grid" aria-label="Sites" aria-rowcount={(total ?? 0) + 1} aria-multiselectable tabIndex={0}
          aria-activedescendant={rows.has(active) ? `site-${active}` : undefined}
          className="group min-h-0 flex-1 overflow-x-hidden overflow-y-auto focus-visible:outline-none"
        >
          <div ref={measure} role="rowgroup" className="sticky top-0 z-10 bg-panel">
            <div role="row" aria-rowindex={1} style={grid} className="grid h-8 items-center border-b border-line text-meta text-text-3">
              <span role="columnheader" aria-label="Select" className="flex justify-center">
                <Checkbox label="Select all sites in this list" checked={chosen === 0 ? false : all && picked.size === 0 ? true : "indeterminate"} onChange={() => (chosen ? clear() : setAll(true))} />
              </span>
              {table.getFlatHeaders().map((h) => {
                const meta = h.column.columnDef.meta as Meta;
                const on = sort === h.column.id;
                const name = flexRender(h.column.columnDef.header, h.getContext());
                return (
                  <span key={h.id} role="columnheader" aria-sort={on ? (order === "asc" ? "ascending" : "descending") : undefined} className="min-w-0 pr-3">
                    {meta.sort === false ? name : (
                      <button type="button" className={cx("press -ml-1 flex h-6 items-center gap-1 rounded-[4px] px-1 hover:text-text", on && "text-text-2")}
                        onClick={() => update({ sort: h.column.id, order: on ? (order === "asc" ? "desc" : "asc") : ["confidence", "last_crawled"].includes(h.column.id) ? "desc" : "asc" })}>
                        {name}
                        {on && (order === "asc" ? <ArrowUp size={11} aria-hidden /> : <ArrowDown size={11} aria-hidden />)}
                      </button>
                    )}
                  </span>
                );
              })}
            </div>
          </div>

          {error && total === undefined ? (
            <Failure what="The sites" error={error} onRetry={retry} />
          ) : total === undefined ? (
            <div aria-busy role="row"><div role="gridcell" aria-label="Loading">
              {Array.from({ length: 14 }, (_, i) => (
                <div key={i} style={{ ...grid, height: ROW }} className="grid items-center"><span />{fit.map((c, n) => <Skeleton key={c} className={n % 2 ? "w-1/2" : "w-2/3"} />)}</div>
              ))}
            </div></div>
          ) : total === 0 ? (
            <div role="row"><div role="gridcell">
              {filtered ? (
                <Empty title="No sites match" action={<Button onClick={() => goTo("")}>Clear filters</Button>}>Remove a filter, or search for something else.</Empty>
              ) : (
                <Empty title="No sites yet">Start a run to search for sites, or add your own list in Settings.</Empty>
              )}
            </div></div>
          ) : (
            <div role="rowgroup" className="relative" style={{ height: virtual.getTotalSize() }}>
              {items.map((item) => {
                const row = model[item.index - base];
                const place = { ...grid, height: ROW, transform: `translateY(${item.start}px)` };
                if (!row) {
                  return <div key={item.key} role="row" aria-rowindex={item.index + 2} style={place} className="absolute inset-x-0 top-0 grid items-center"><span role="gridcell" />{fit.map((c) => <span key={c} role="gridcell"><Skeleton className="w-1/2" /></span>)}</div>;
                }
                const s = row.original;
                const mark = isChosen(s.id);
                const current = item.index === active;
                return (
                  <div
                    key={item.key} id={`site-${item.index}`} role="row" aria-rowindex={item.index + 2} aria-selected={mark} style={place}
                    onClick={(e) => {
                      if ((e.target as HTMLElement).closest("[data-pick]")) return;
                      open(item.index, false);
                    }}
                    className={cx(
                      "absolute inset-x-0 top-0 grid items-center border-b border-line/50",
                      mark ? "bg-selection" : s.id === openId ? "bg-selected" : "hover:bg-hover",
                      current && "group-focus-visible:shadow-[inset_2px_0_0_var(--accent-text)]",
                      current && byKey && "shadow-[inset_2px_0_0_var(--accent-text)]",
                    )}
                  >
                    <span role="gridcell" data-pick className="flex h-full items-center justify-center" onClick={(e) => {
                      if (e.shiftKey) { e.preventDefault(); choose(anchor.current, item.index, true); }
                      anchor.current = item.index;
                      setActive(item.index);
                    }}>
                      <Checkbox tabIndex={-1} label={`Select ${s.domain}`} checked={mark} onChange={(on) => choose(item.index, item.index, on)} />
                    </span>
                    {row.getVisibleCells().map((cell) => (
                      <span key={cell.id} role="gridcell" className="flex min-w-0 items-center pr-3">{flexRender(cell.column.columnDef.cell, cell.getContext())}</span>
                    ))}
                  </div>
                );
              })}
            </div>
          )}
        </div>
      </div>

      {openId && <SitePanel id={openId} focusOnOpen={byKey} onClose={close} />}

      <Dialog
        open={asking !== null} onClose={() => setAsking(null)}
        title={asking === "view" ? "Save this view" : asking === "set_niche" ? `Change the niche of ${count(chosen, "site")}` : asking === "recrawl" ? `Re-crawl ${count(chosen, "site")}?` : asking === "include" ? `Include ${count(chosen, "site")} again?` : `Exclude ${count(chosen, "site")}?`}
        description={asking === "recrawl" ? "Uses no searches. Every site is visited again, slowly and within its robots.txt." : asking === "exclude" ? "They leave all lists, exports and future runs. Their data is kept, and you can include them again." : undefined}
        footer={<>
          <Button onClick={() => setAsking(null)}>Cancel</Button>
          <Button kind="primary" busy={bulk.isPending} disabled={asking === "view" && !answer.trim()} onClick={() => (asking === "view" ? void saveView() : asking && act(asking, answer))}>
            {asking === "set_niche" ? "Change niche" : asking === "recrawl" ? "Re-crawl" : asking === "include" ? "Include again" : asking === "exclude" ? "Exclude" : "Save view"}
          </Button>
        </>}
      >
        {asking === "view" && (
          <Field label="Name" htmlFor="view-name" hint={active_chips.map((c) => `${c.name}: ${c.value}`).join(" · ") || "All sites"}>
            <Input id="view-name" autoFocus value={answer} maxLength={80} onChange={(e) => setAnswer(e.target.value)} onKeyDown={(e) => e.key === "Enter" && answer.trim() && void saveView()} />
          </Field>
        )}
        {asking === "set_niche" && (
          <Field label="Niche" htmlFor="niche" hint="Leave empty for no niche.">
            <input id="niche" list="niches" autoFocus className={`${fieldClass} w-full`} value={answer} maxLength={100} onChange={(e) => setAnswer(e.target.value)} />
            <datalist id="niches">{facetValues(facets.data, "niche").filter(([v]) => v !== "none").map(([v]) => <option key={v} value={v} />)}</datalist>
          </Field>
        )}
      </Dialog>
    </div>
  );
}
