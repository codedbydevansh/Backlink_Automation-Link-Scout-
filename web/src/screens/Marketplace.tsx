import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Ban, Bookmark, BookmarkCheck, ChevronDown, ChevronLeft, ChevronRight, Download, Filter, Search, Undo2 } from "lucide-react";
import { type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { type Facets, type FilterIn, http, type MarketSite, ok, type Selection } from "../api/client";
import { cx } from "../lib/cx";
import { useBulk, useCategories, useExport, useMarketFacets } from "../lib/data";
import { chips, facetValues, filterQuery, HAS, type ListKey, readFilter, valueName } from "../lib/filters";
import { count, num, shortDate } from "../lib/format";
import { useKeys } from "../lib/keys";
import { Button, Chip, ExternalLink, IconButton, Input } from "../ui/basics";
import { Checkbox, Menu, MenuItem, MenuLine } from "../ui/overlays";
import { Header } from "../ui/shell";
import { Empty, Failure, Skeleton } from "../ui/states";
import { LabelBadge } from "../ui/status";
import { SitePanel } from "./SitePanel";

const PAGE = 25;
const SORTS: Record<string, string> = {
  "confidence.desc": "Best link evidence",
  "first_seen.desc": "Newest first",
  "last_crawled.desc": "Last checked",
  "domain.asc": "Domain, A to Z",
  "category.asc": "Category, A to Z",
};
const SHORT = 6; // values shown before "Show more"
type GroupKey = Exclude<ListKey, "has" | "status" | "niche">;
const GROUPS: [GroupKey, string][] = [
  ["category", "Category"], ["label", "Link type"], ["pricing", "Guest post price"], ["language", "Language"],
];

/* ------------------------------------------------------------------------ filters */

function Group({ title, children }: { title: string; children: ReactNode }) {
  return (
    <fieldset className="border-b border-line py-3">
      <legend className="float-left mb-1 font-medium text-text">{title}</legend>
      <div className="clear-both">{children}</div>
    </fieldset>
  );
}

function Values({ name, title, facets, chosen, onToggle }: {
  name: GroupKey; title: string; facets: Facets | undefined; chosen: string[]; onToggle: (value: string, on: boolean) => void;
}) {
  const [all, setAll] = useState(false);
  const known = facetValues(facets, name);
  // a chosen value stays visible, also when no site has it any more
  const values: [string, number][] = [...known, ...chosen.filter((v) => !known.some(([k]) => k === v)).map((v): [string, number] => [v, 0])];
  const shown = all ? values : values.filter(([v], i) => i < SHORT || chosen.includes(v));
  if (facets && !values.length) return null;
  return (
    <Group title={title}>
      {!facets && <Skeleton className="my-2 w-2/3" />}
      {shown.map(([v, n]) => (
        <div key={v} className="flex items-center justify-between gap-2">
          <Checkbox showLabel label={valueName(name, v)} checked={chosen.includes(v)} onChange={(on) => onToggle(v, on)} />
          <span className="text-meta text-text-3">{num(n)}</span>
        </div>
      ))}
      {values.length > SHORT && (
        <Button kind="quiet" className="-ml-2.5 text-meta" aria-expanded={all} onClick={() => setAll(!all)}>
          {all ? "Show fewer" : `Show all ${values.length}`}
        </Button>
      )}
    </Group>
  );
}

/* --------------------------------------------------------------------------- card */

function Fact({ name, children, missing }: { name: string; children: ReactNode; missing?: boolean }) {
  return (
    <div className="min-w-0">
      <dt className="text-meta text-text-3">{name}</dt>
      <dd className={cx("wrap-any", missing ? "text-text-3" : "text-text")}>{children}</dd>
    </div>
  );
}

function Card({ site: s, open, busy, onOpen, onAct }: {
  site: MarketSite; open: boolean; busy: boolean; onOpen: () => void;
  onAct: (action: "shortlist" | "unshortlist" | "exclude" | "include" | "set_category", category?: string | null) => void;
}) {
  const categories = useCategories();
  const price = s.pricing && s.pricing !== "not_stated";
  return (
    <li className={cx("rounded-panel border bg-panel", open ? "border-accent" : "border-line")}>
      <article aria-label={s.domain}>
        <div className="flex flex-wrap items-start gap-x-3 gap-y-2 px-4 pt-3">
          <div className="min-w-0 flex-1 basis-52">
            <h2 className="min-w-0">
              <button type="button" onClick={onOpen} className="press wrap-any rounded-[4px] text-left text-[15px] font-semibold text-text hover:text-accent-text">{s.domain}</button>
            </h2>
            {s.site_name && <p className="wrap-any line-clamp-1 text-meta text-text-3">{s.site_name}</p>}
          </div>
          <div className="flex items-center gap-1">
            <Menu align="end" trigger={
              <Button aria-label={`${s.category ?? "Category not known"}. Change the category of ${s.domain}`} disabled={busy}>
                <span className={s.category ? undefined : "text-text-3"}>{s.category ?? "Category not known"}</span><ChevronDown size={12} aria-hidden />
              </Button>
            }>
              {categories.data?.map((c) => <MenuItem key={c} onSelect={() => onAct("set_category", c)}>{c}</MenuItem>)}
              <MenuLine />
              <MenuItem onSelect={() => onAct("set_category", null)}>Not known</MenuItem>
            </Menu>
            <IconButton
              label={s.shortlisted ? "Take off the shortlist" : "Add to the shortlist"} aria-pressed={s.shortlisted} disabled={busy}
              className={s.shortlisted ? "text-accent-text" : undefined} onClick={() => onAct(s.shortlisted ? "unshortlist" : "shortlist")}
            >
              {s.shortlisted ? <BookmarkCheck size={15} /> : <Bookmark size={15} />}
            </IconButton>
            <IconButton label={s.excluded ? "Include again" : "Exclude this site"} disabled={busy} onClick={() => onAct(s.excluded ? "include" : "exclude")}>
              {s.excluded ? <Undo2 size={15} /> : <Ban size={15} />}
            </IconButton>
          </div>
        </div>

        <dl className="grid grid-cols-[repeat(auto-fill,minmax(128px,1fr))] gap-x-4 gap-y-3 px-4 py-3">
          <Fact name="Guest post price" missing={!price}>{valueName("pricing", s.pricing ?? "not_stated")}</Fact>
          <Fact name="Link type">
            <LabelBadge label={s.label} byHand={s.manual} />
            {s.needs_review && s.label !== "unknown" && <span className="ml-1.5 text-meta text-warn">not sure</span>}
          </Fact>
          <Fact name="Article length" missing={!s.word_count}>{s.word_count ?? "Not stated"}</Fact>
          <Fact name="Contact" missing={!s.contacts.length}>
            {[s.emails > 0 && count(s.emails, "email"), s.contacts.includes("form") && "form"].filter(Boolean).join(", ") || "None found"}
          </Fact>
          <Fact name="Language" missing={!s.language}>
            {[valueName("language", s.language ?? "none"), s.country].filter(Boolean).join(", ")}
          </Fact>
        </dl>

        {(price || s.topics.length > 0) && (
          <div className="flex flex-col gap-1 px-4 pb-3 text-meta">
            {price && s.pricing_text && <p className="wrap-any line-clamp-2"><span className="text-text-3">The page says: </span>“{s.pricing_text}”</p>}
            {s.topics.length > 0 && <p className="wrap-any line-clamp-2"><span className="text-text-3">Accepts: </span>{s.topics.join(", ")}</p>}
          </div>
        )}

        <footer className="flex flex-wrap items-center gap-x-4 gap-y-1 border-t border-line px-4 py-2 text-meta">
          <span className="text-text-3">Found {shortDate(s.first_seen)}</span>
          <span className="ml-auto flex flex-wrap gap-x-4 gap-y-1">
            {s.sample_url && <ExternalLink url={s.sample_url}>Sample article</ExternalLink>}
            <ExternalLink url={s.guide_url}>Guidelines</ExternalLink>
            <ExternalLink url={`https://${s.domain}/`}>Open site</ExternalLink>
          </span>
        </footer>
      </article>
    </li>
  );
}

/* --------------------------------------------------------------------------- page */

export function Marketplace() {
  const [params, setParams] = useSearchParams();
  const filter = useMemo((): FilterIn => ({ ...readFilter(params), stage: null, status: [] }), [params]);
  const sorting = SORTS[params.get("sort") ?? ""] ? (params.get("sort") as string) : "confidence.desc";
  const page = Math.max(1, Math.floor(Number(params.get("page"))) || 1);
  const openId = Number(params.get("site")) || null;
  const [narrow, setNarrow] = useState(false); // small windows: the filters are folded away
  const scroller = useRef<HTMLDivElement>(null);

  const update = useCallback(
    (changes: Record<string, string | string[] | null>, keepPage = false) =>
      setParams((old) => {
        const next = new URLSearchParams(old);
        if (!keepPage) next.delete("page");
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
    const wait = setTimeout(() => update({ q: text || null }), 150);
    return () => clearTimeout(wait);
  }, [text, filter.q, update]);
  const toggle = (key: ListKey, value: string, on: boolean) => {
    const now = (filter[key] ?? []) as string[];
    update({ [key]: on ? [...now, value] : now.filter((v) => v !== value) });
  };

  const query = filterQuery(filter);
  const [sort, order] = sorting.split(".") as [string, "asc" | "desc"];
  const { data, error, refetch, isPlaceholderData } = useQuery({
    queryKey: ["sites", "market", query, sorting, page],
    queryFn: ({ signal }) =>
      ok(http.GET("/api/market", { signal, params: { query: { ...query, sort, order, limit: PAGE, offset: (page - 1) * PAGE } as object } })),
    placeholderData: keepPreviousData,
    staleTime: 5_000,
  });
  const pages = Math.max(1, Math.ceil((data?.total ?? 0) / PAGE));
  useEffect(() => {
    if (data && !isPlaceholderData && page > pages) update({ page: pages > 1 ? String(pages) : null }, true);
  }, [data, isPlaceholderData, page, pages, update]);
  const goTo = (n: number) => {
    update({ page: n > 1 ? String(n) : null }, true);
    scroller.current?.scrollTo({ top: 0 });
  };

  const facets = useMarketFacets();
  const bulk = useBulk();
  const exportCsv = useExport();
  // the same sites as in the list: crawled, with a guest post page
  const everything: Selection = { filter: { ...filter, stage: "stored", has: [...new Set([...(filter.has ?? []), "guidelines" as const])] }, without: [] };

  const close = useCallback(() => update({ site: null }, true), [update]);
  useKeys({
    "/": () => document.getElementById("market-search")?.focus(),
    Escape: () => openId && close(),
  });
  const view = filter.excluded ? "excluded" : filter.shortlisted ? "shortlist" : "all";
  const active = chips({ ...filter, excluded: false, shortlisted: false });
  const clearAll = () => setParams((old) => {
    const next = new URLSearchParams();
    for (const key of ["excluded", "shortlisted", "sort"]) if (old.has(key)) next.set(key, old.get(key) as string);
    return next;
  }, { replace: true });

  return (
    <div className="flex h-full">
      <div className="flex min-w-0 flex-1 flex-col">
        <Header title="Marketplace" aside={data && <span className="text-text-3">{num(data.total)}</span>}>
          <div className="relative max-sm:w-full">
            <Search size={13} aria-hidden className="pointer-events-none absolute top-2.5 left-2.5 text-text-3" />
            <Input
              id="market-search" type="search" aria-label="Search the marketplace" placeholder="Search domain or name"
              value={text} onChange={(e) => setText(e.target.value)}
              className="w-full pl-7.5 sm:w-52 [&::-webkit-search-cancel-button]:hidden"
            />
          </div>
          <Menu align="end" trigger={<Button aria-label={`${SORTS[sorting]}. Change the order`}>{SORTS[sorting]} <ChevronDown size={12} aria-hidden /></Button>}>
            {Object.entries(SORTS).map(([value, name]) => <MenuItem key={value} onSelect={() => update({ sort: value })}>{name}</MenuItem>)}
          </Menu>
          <Button icon={<Download size={13} />} busy={exportCsv.isPending} disabled={!data?.total} onClick={() => exportCsv.mutate(everything)}>Export {num(data?.total ?? 0)}</Button>
        </Header>

        <div className="flex min-h-10 shrink-0 flex-wrap items-center gap-1.5 border-b border-line px-4 pb-2 md:px-6">
          <div role="group" aria-label="Which sites" className="mr-2 flex gap-0.5">
            {([["all", "All sites", {}], ["shortlist", "Shortlist", { shortlisted: "true" }], ["excluded", "Excluded", { excluded: "true" }]] as const).map(([key, name, set]) => (
              <button key={key} type="button" aria-pressed={view === key} onClick={() => update({ shortlisted: null, excluded: null, ...set })}
                className={cx("press h-7 rounded-control px-2.5 font-medium", view === key ? "bg-selected text-text" : "text-text-3 hover:bg-hover hover:text-text")}>
                {name}
              </button>
            ))}
          </div>
          <Button className="lg:hidden" icon={<Filter size={13} />} aria-expanded={narrow} onClick={() => setNarrow(!narrow)}>Filters</Button>
          {active.map((c) => <Chip key={c.key} name={GROUPS.find(([key]) => key === c.key)?.[1] ?? c.name} value={c.value} onRemove={() => update({ [c.key]: null })} />)}
          {active.length > 1 && <Button kind="quiet" className="h-6 text-meta" onClick={clearAll}>Clear all</Button>}
        </div>

        <div ref={scroller} className="min-h-0 flex-1 overflow-y-auto lg:flex">
          <section aria-label="Filters" className={cx("shrink-0 px-4 pb-4 md:px-6 lg:block lg:w-60 lg:pr-4", !narrow && "max-lg:hidden")}>
            {GROUPS.map(([name, title]) => (
              <Values key={name} name={name} title={title} facets={facets.data} chosen={(filter[name] ?? []) as string[]} onToggle={(v, on) => toggle(name, v, on)} />
            ))}
            <Group title="Contact">
              {(["email", "form"] as const).map((v) => <Checkbox key={v} showLabel label={HAS[v] ?? v} checked={filter.has?.includes(v) ?? false} onChange={(on) => toggle("has", v, on)} />)}
            </Group>
          </section>

          <div className="min-w-0 flex-1 px-4 py-4 md:px-6 lg:border-l lg:border-line" aria-busy={!data && !error}>
            {error && !data ? (
              <Failure what="The marketplace" error={error} onRetry={() => void refetch()} />
            ) : !data ? (
              <div className="flex flex-col gap-3">{Array.from({ length: 4 }, (_, i) => <Skeleton key={i} className="h-36" />)}</div>
            ) : data.total === 0 ? (
              active.length > 0 || filter.q ? (
                <Empty title="No sites match" action={<Button onClick={clearAll}>Clear filters</Button>}>Remove a filter, or search for something else.</Empty>
              ) : view === "shortlist" ? (
                <Empty title="Your shortlist is empty">Press the bookmark on a site to keep it here.</Empty>
              ) : view === "excluded" ? (
                <Empty title="No excluded sites">An excluded site leaves all lists, exports and future runs. You can take it back here.</Empty>
              ) : (
                <Empty title="No guest post sites yet">Sites appear here once a run finds their guest post page.</Empty>
              )
            ) : (
              <>
                <ul aria-label="Marketplace sites" className="flex flex-col gap-3">
                  {data.rows.map((s) => (
                    <Card
                      key={s.id} site={s} open={s.id === openId} busy={bulk.isPending} onOpen={() => update({ site: String(s.id) }, true)}
                      onAct={(action, category) => bulk.mutate({ action, category: category ?? null, selection: { ids: [s.id], without: [] } })}
                    />
                  ))}
                </ul>
                <nav aria-label="Pages" className="mt-4 flex items-center justify-between text-text-3">
                  <span>{num((page - 1) * PAGE + 1)} to {num((page - 1) * PAGE + data.rows.length)} of {num(data.total)}</span>
                  <span className="flex items-center gap-1">
                    <IconButton label="Previous page" disabled={page <= 1} onClick={() => goTo(page - 1)}><ChevronLeft size={15} /></IconButton>
                    <span>Page {num(page)} of {num(pages)}</span>
                    <IconButton label="Next page" disabled={page >= pages} onClick={() => goTo(page + 1)}><ChevronRight size={15} /></IconButton>
                  </span>
                </nav>
              </>
            )}
          </div>
        </div>
      </div>
      {openId && <SitePanel id={openId} focusOnOpen onClose={close} />}
    </div>
  );
}
