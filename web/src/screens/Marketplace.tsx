import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Ban, Bookmark, BookmarkCheck, ChevronDown, ChevronLeft, ChevronRight, Download, Filter, Info, Search, Undo2 } from "lucide-react";
import { type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { type Facets, type FilterIn, http, type MarketSite, ok, type Selection } from "../api/client";
import { cx } from "../lib/cx";
import { useBulk, useCategories, useExport, useMarketFacets } from "../lib/data";
import { chips, facetValues, filterQuery, HAS, type LimitKey, LIMITS, type ListKey, readFilter, readLimit, valueName } from "../lib/filters";
import { count, num, short, shortDate, yearsSince } from "../lib/format";
import { useKeys } from "../lib/keys";
import { Button, Chip, ExternalLink, IconButton, Input } from "../ui/basics";
import { Checkbox, Dialog, Menu, MenuItem, MenuLine, Tip } from "../ui/overlays";
import { Header } from "../ui/shell";
import { Empty, Failure, Skeleton } from "../ui/states";
import { LabelBadge } from "../ui/status";
import { NumbersButton } from "./Numbers";
import { SitePanel } from "./SitePanel";

const PAGE = 25;
const SORTS: Record<string, string> = {
  "confidence.desc": "Best link evidence",
  "traffic.desc": "Most traffic",
  "link_rank.desc": "Highest link rank",
  "linking_sites.desc": "Most linking sites",
  "spam_score.asc": "Lowest spam score",
  "registered_on.asc": "Oldest domain",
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

function Limit({ name, label, value, onChange }: { name: LimitKey; label: string; value: number | null; onChange: (value: string | null) => void }) {
  const [text, setText] = useState(value === null ? "" : String(value));
  useEffect(() => setText((old) => (readLimit(name, old) === value ? old : value === null ? "" : String(value))), [name, value]);
  const wrong = text.trim() !== "" && readLimit(name, text) === null;
  useEffect(() => {
    if (wrong || readLimit(name, text) === value) return;
    const wait = setTimeout(() => onChange(text.trim() || null), 300);
    return () => clearTimeout(wait);
  }, [text, value, wrong, name, onChange]);
  return (
    <div className="mb-2">
      <label htmlFor={name} className="mb-1 block text-meta text-text-3">{label}</label>
      <Input id={name} inputMode="numeric" value={text} aria-invalid={wrong} aria-describedby={wrong ? `${name}-wrong` : undefined} onChange={(e) => setText(e.target.value)} />
      {wrong && <p id={`${name}-wrong`} role="alert" className="mt-1 text-meta text-bad">A whole number from 0{LIMITS[name] <= 100 ? ` to ${LIMITS[name]}` : ""}.</p>}
    </div>
  );
}

/* --------------------------------------------------------------------------- card */

/** What each number means. The same words stand in the tips and in "About these numbers". */
const ABOUT = {
  "Link rank": "How strong the links to this site are, from 0 to 100. Higher is better. It comes from DataForSEO and is not the DR of Ahrefs.",
  "Linking sites": "How many different websites link to this site. More useful than the number of backlinks.",
  Backlinks: "All links from other websites. One website can give thousands of them.",
  "Monthly traffic": "Estimated visits from Google in one month, all countries together. An estimate, not a measurement.",
  "Google keywords": "On how many Google result pages the site appears, as far as DataForSEO knows.",
  "Spam score": "Signs of a low-quality site, from 0% to 100%. Lower is better.",
  "Domain age": "Time since the domain was registered, from the public domain records.",
  "Link evidence": "How sure Link Scout is about the link type, from the links in real guest articles.",
} as const;

function Row({ name, children, missing, exact }: { name: string; children: ReactNode; missing?: boolean; exact?: string }) {
  const about = (ABOUT as Record<string, string>)[name];
  return (
    <div className="flex items-baseline justify-between gap-3">
      <dt className="shrink-0 text-text-3">
        {about ? <Tip text={about}><span className="cursor-help">{name}</span></Tip> : name}
      </dt>
      <dd title={exact} className={cx("wrap-any min-w-0 text-right", missing ? "text-text-3" : "font-medium text-text")}>{children}</dd>
    </div>
  );
}

function Block({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section aria-label={title} className="min-w-0">
      <h3 className="mb-1 text-meta font-semibold text-text">{title}</h3>
      <dl className="flex flex-col gap-1">{children}</dl>
    </section>
  );
}

/** "Not checked": never asked. "No data": asked, and the source knows nothing. */
function Amount({ name, value, asked, show = short }: { name: string; value: number | null | undefined; asked: boolean; show?: (n: number) => string }) {
  if (!asked && value == null) return <Row name={name} missing>Not checked</Row>;
  if (value == null) return <Row name={name} missing>No data</Row>;
  return <Row name={name} exact={num(value)}>{show(value)}</Row>;
}

const age = (day: string) => {
  const years = yearsSince(day);
  return years ? count(years, "year") : "Under 1 year";
};

function Card({ site: s, open, busy, onOpen, onAct }: {
  site: MarketSite; open: boolean; busy: boolean; onOpen: () => void;
  onAct: (action: "shortlist" | "unshortlist" | "exclude" | "include" | "set_category", category?: string | null) => void;
}) {
  const categories = useCategories();
  const price = s.pricing && s.pricing !== "not_stated";
  const n = s.numbers;
  const asked = Boolean(n?.checked_at);
  return (
    <li className={cx("rounded-panel border bg-panel", open ? "border-accent" : "border-line")}>
      <article aria-label={s.domain}>
        <div className="flex flex-wrap items-start gap-x-3 gap-y-2 px-4 pt-3">
          <div className="min-w-0 flex-1 basis-52">
            <h2 className="min-w-0">
              <button type="button" onClick={onOpen} className="press wrap-any rounded-[4px] text-left text-[15px] font-semibold text-text hover:text-accent-text">{s.domain}</button>
            </h2>
            <p className="wrap-any line-clamp-1 text-meta text-text-3">{[s.site_name, s.language && valueName("language", s.language)].filter(Boolean).join(" · ")}</p>
          </div>
          <dl className="mr-2">
            <dt className="text-meta text-text-3">Guest post price</dt>
            <dd className={price ? "font-semibold text-text" : "text-text-3"}>{valueName("pricing", s.pricing ?? "not_stated")}</dd>
          </dl>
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

        <div className="grid grid-cols-[repeat(auto-fit,minmax(190px,1fr))] gap-x-8 gap-y-4 px-4 py-3">
          <Block title="Authority">
            <Amount name="Link rank" value={n?.link_rank} asked={asked} />
            <Amount name="Linking sites" value={n?.linking_sites} asked={asked} />
            <Amount name="Backlinks" value={n?.backlinks} asked={asked} />
          </Block>
          <Block title="Reach">
            <Amount name="Monthly traffic" value={n?.traffic} asked={asked} show={(v) => (v < 100 ? "< 100" : short(v))} />
            <Amount name="Google keywords" value={n?.keywords} asked={asked} />
            <Row name="Country" missing={!s.country}>{s.country ?? "Not known"}</Row>
          </Block>
          <Block title="Trust and risk">
            <Amount name="Spam score" value={n?.spam_score} asked={asked} show={(v) => `${v}%`} />
            <Row name="Domain age" missing={!n?.registered_on} exact={n?.registered_on ? `Registered ${shortDate(n.registered_on)}` : undefined}>
              {n?.registered_on ? age(n.registered_on) : n?.age_checked_at ? "No data" : "Not checked"}
            </Row>
            <Row name="Link evidence" missing={!s.confidence}>{s.confidence ? `${Math.round(s.confidence * 100)}%` : "None yet"}</Row>
          </Block>
          <Block title="Order terms">
            <Row name="Link type"><LabelBadge label={s.label} byHand={s.manual} /></Row>
            <Row name="Article length" missing={!s.word_count}>{s.word_count ?? "Not stated"}</Row>
            <Row name="Contact" missing={!s.contacts.length}>
              {[s.emails > 0 && count(s.emails, "email"), s.contacts.includes("form") && "form"].filter(Boolean).join(", ") || "None found"}
            </Row>
          </Block>
        </div>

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
  const [about, setAbout] = useState(false);
  const [narrow, setNarrow] = useState(false); // small windows: the filters are folded away
  const scroller = useRef<HTMLDivElement>(null);

  const update = useCallback(
    (changes: Record<string, string | string[] | null>, keepPage = false) =>
      setParams(() => {
        // from the address itself: two changes in the same moment would both start from the
        // same old state here, and the second would undo the first
        const next = new URLSearchParams(window.location.search);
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

  const limits = useMemo(() => ({
    min_traffic: (v: string | null) => update({ min_traffic: v }),
    min_rank: (v: string | null) => update({ min_rank: v }),
    max_spam: (v: string | null) => update({ max_spam: v }),
  }), [update]);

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
          <NumbersButton />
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
            <Group title="Numbers">
              <Limit name="min_traffic" label="Monthly traffic, at least" value={filter.min_traffic ?? null} onChange={limits.min_traffic} />
              <Limit name="min_rank" label="Link rank, at least (0 to 100)" value={filter.min_rank ?? null} onChange={limits.min_rank} />
              <Limit name="max_spam" label="Spam score, at most (%)" value={filter.max_spam ?? null} onChange={limits.max_spam} />
              <Button kind="quiet" className="-ml-2.5 text-meta" icon={<Info size={13} />} onClick={() => setAbout(true)}>About these numbers</Button>
            </Group>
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
      <Dialog open={about} onClose={() => setAbout(false)} title="About these numbers" description="They come from outside sources, not from the sites themselves. Look at several of them together, and at a sample article." width={520}>
        <dl className="flex flex-col gap-3">
          {Object.entries(ABOUT).map(([name, text]) => (
            <div key={name}><dt className="font-medium text-text">{name}</dt><dd className="text-text-2">{text}</dd></div>
          ))}
        </dl>
      </Dialog>
    </div>
  );
}
