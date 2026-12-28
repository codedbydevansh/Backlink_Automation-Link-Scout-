import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { ArrowLeft, Play } from "lucide-react";
import { useVirtualizer } from "@tanstack/react-virtual";
import { type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { ApiError, http, type LogLine, ok, type Run, type RunDetail } from "../api/client";
import { cx } from "../lib/cx";
import { useOverview, useRunAction } from "../lib/data";
import { clockTime, count, fullDate, money, num } from "../lib/format";
import { onControl, useKeys } from "../lib/keys";
import { overlay } from "../lib/store";
import { Button, Input, Section } from "../ui/basics";
import { Checkbox, Menu, MenuItem } from "../ui/overlays";
import { Header } from "../ui/shell";
import { Empty, Failure, Skeleton } from "../ui/states";
import { Notice, RunStatus } from "../ui/status";
import { NumbersOfRun } from "./Numbers";
import { Elapsed, progressText } from "./Overview";
import { RunControls } from "./RunControls";

const SOURCES: Record<string, string> = { dashboard: "Dashboard", cli: "Command line", schedule: "Schedule", scheduler: "Schedule", recrawl: "Re-crawl", retry: "Retry", import: "Your file" };
const PAGE = 50;

export function Runs() {
  const navigate = useNavigate();
  const [limit, setLimit] = useState(PAGE);
  const [active, setActive] = useState(-1);
  const { data: overview } = useOverview();
  const { data, error, refetch } = useQuery({
    queryKey: ["runs", limit],
    queryFn: () => ok(http.GET("/api/runs", { params: { query: { limit } } })),
    placeholderData: keepPreviousData,
  });
  const runs = data?.runs ?? [];
  const move = (step: number) => {
    const next = Math.min(Math.max(active + step, 0), runs.length - 1);
    setActive(next);
    document.getElementById(`run-${next}`)?.focus();
  };
  useKeys({
    j: () => move(1), k: () => move(-1), ArrowDown: () => move(1), ArrowUp: () => move(-1),
    Enter: (e) => { const r = runs[active]; if (onControl(e)) (e.target as HTMLElement).click(); else if (r) void navigate(`/runs/${r.run_id}`); },
  });
  return (
    <div className="flex h-full flex-col">
      <Header title="Runs" aside={data && <span className="text-text-3">{num(data.total)}</span>}>
        {overview && !overview.active && <Button kind="primary" icon={<Play size={13} />} onClick={() => overlay.set("start")}>Start run</Button>}
      </Header>
      <div className="min-h-0 flex-1 overflow-auto px-4 pb-6 md:px-6">
        {error && !data ? <Failure what="The runs" error={error} onRetry={() => void refetch()} />
          : data && !runs.length ? <Empty title="No run yet">Start a run to search for sites and check their links.</Empty>
          : (
            <table className="w-full sm:min-w-[720px] border-collapse text-right">
              <thead className="sticky top-0 bg-panel">
                <tr className="h-8 text-meta text-text-3 [&>th]:border-b [&>th]:border-line [&>th]:font-normal">
                  <th scope="col" className="text-left">Started</th><th scope="col" className="text-left">Status</th><th scope="col" className="text-left max-sm:hidden">Started by</th>
                  <th scope="col" className="max-sm:hidden">Duration</th><th scope="col">Sites</th><th scope="col" className="max-sm:hidden">Stored</th><th scope="col" className="max-sm:hidden">Skipped</th><th scope="col">Failed</th><th scope="col" className="max-sm:hidden">Searches</th>
                </tr>
              </thead>
              <tbody>
                {!data && Array.from({ length: 8 }, (_, i) => <tr key={i} className="h-9"><td colSpan={9}><Skeleton /></td></tr>)}
                {runs.map((r, i) => (
                  <tr key={r.run_id} onClick={() => void navigate(`/runs/${r.run_id}`)} className="h-9 border-b border-line/50 text-text-2 hover:bg-hover">
                    <td className="text-left"><Link id={`run-${i}`} to={`/runs/${r.run_id}`} onFocus={() => setActive(i)} onClick={(e) => e.stopPropagation()} className="font-medium text-text hover:underline">{fullDate(r.started_at)}</Link></td>
                    <td className="text-left"><RunStatus state={r.status} /></td>
                    <td className="max-w-40 truncate text-left text-text-3 max-sm:hidden">{[r.requested_by, SOURCES[r.source] ?? r.source].filter(Boolean).join(", ")}</td>
                    <td className="max-sm:hidden"><Elapsed run={r} /></td><td>{num(r.total)}</td><td className="max-sm:hidden">{num(r.crawled)}</td><td className="max-sm:hidden">{num(r.skipped)}</td><td>{num(r.failed)}</td><td className="max-sm:hidden">{num(r.searches_used)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        {data && data.total > runs.length && <Button className="mt-3" onClick={() => setLimit(limit + PAGE)}>Show more</Button>}
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------------- one run */

function Causes({ title, causes, action, note }: { title: string; causes: RunDetail["failures"]; action?: ReactNode; note?: string }) {
  return (
    <Section title={title} aside={action}>
      {note && <p className="-mt-1 mb-2 text-text-3">{note}</p>}
      <ul className="border-t border-line">
        {causes.map((c) => (
          <li key={c.key} className="flex gap-3 border-b border-line/50 py-2">
            <span className="w-10 shrink-0 text-right text-text">{num(c.count)}</span>
            <span className="min-w-0">
              <span className="text-text">{c.label}</span>
              <span className="block truncate text-meta text-text-3" title={c.sites.join(", ")}>{c.sites.slice(0, 2).join(", ")}{c.count > 2 && `, ${num(c.count - 2)} more`}</span>
            </span>
          </li>
        ))}
      </ul>
    </Section>
  );
}

const LEVELS = { all: "All lines", warning: "Warnings and errors", error: "Errors" } as const;
const LEVEL_WORD = { info: "", warning: "Warning", error: "Error" } as const;
const KEEP = 5_000;

function Log({ run }: { run: Run }) {
  const { data: overview } = useOverview();
  const [site, setSite] = useState("");
  const [level, setLevel] = useState<keyof typeof LEVELS>("all");
  const [follow, setFollow] = useState(run.can_stop);
  const [lines, setLines] = useState<LogLine[]>([]);
  const [more, setMore] = useState(false);
  const [state, setState] = useState<"loading" | "ready" | "failed">("loading");
  const box = useRef<HTMLDivElement>(null);
  const asked = useRef(0);
  const last = useRef(0);

  const fetchLines = useCallback(
    (range: { after?: number; before?: number }) =>
      ok(http.GET("/api/runs/{run_id}/log", { params: { path: { run_id: run.run_id }, query: { ...range, site, level: level === "all" ? undefined : level } } })),
    [run.run_id, site, level],
  );
  const load = useCallback(async () => {
    const mine = ++asked.current;
    try {
      const page = await fetchLines({});
      if (mine !== asked.current) return;
      setLines(page.lines);
      last.current = page.lines.at(-1)?.id ?? 0;
      setMore(page.more);
      setState("ready");
    } catch {
      if (mine === asked.current) setState("failed");
    }
  }, [fetchLines]);
  useEffect(() => {
    const wait = setTimeout(() => void load(), 150);
    return () => clearTimeout(wait);
  }, [load]);

  const newest = overview?.last_log_id ?? 0;
  useEffect(() => {
    if (state !== "ready" || newest <= last.current) return;
    const mine = asked.current;
    void fetchLines({ after: last.current }).then((page) => {
      if (mine !== asked.current || !page.lines.length) return;
      last.current = page.lines.at(-1)?.id ?? last.current;
      setLines((old) => [...old, ...page.lines.filter((l) => l.id > (old.at(-1)?.id ?? 0))].slice(-KEEP));
    }, () => undefined); // the next update tries again
  }, [newest, state, fetchLines]);

  const virtual = useVirtualizer({ count: lines.length, getScrollElement: () => box.current, estimateSize: () => 24, overscan: 20, getItemKey: (i) => lines[i]?.id ?? i });
  useEffect(() => {
    if (follow && lines.length) virtual.scrollToIndex(lines.length - 1, { align: "end" });
  }, [follow, lines, virtual]);

  return (
    <Section
      title="Log"
      aside={
        <div className="flex flex-wrap items-center gap-2">
          <Input type="search" aria-label="Filter the log by site" placeholder="Site" value={site} onChange={(e) => setSite(e.target.value)} className="h-7 w-36" />
          <Menu align="end" trigger={<Button>{LEVELS[level]}</Button>}>
            {(Object.keys(LEVELS) as (keyof typeof LEVELS)[]).map((l) => <MenuItem key={l} onSelect={() => setLevel(l)}>{LEVELS[l]}</MenuItem>)}
          </Menu>
          <Checkbox showLabel label="Follow" checked={follow} onChange={setFollow} />
        </div>
      }
    >
      <div ref={box} tabIndex={0} role="log" aria-live="off" aria-label="Log lines" onWheel={(e) => e.deltaY < 0 && setFollow(false)} className="h-[360px] overflow-y-auto border-y border-line">
        {state === "failed" ? <Failure what="The log" error={new Error("The server did not answer.")} onRetry={() => { setState("loading"); void load(); }} />
          : state === "loading" ? <div aria-busy className="flex flex-col gap-3 py-3">{Array.from({ length: 10 }, (_, i) => <Skeleton key={i} className="w-3/4" />)}</div>
          : !lines.length ? <Empty title={site || level !== "all" ? "No line matches" : "No log yet"}>{site || level !== "all" ? "Change the site or the level." : "Lines appear here as soon as a site is crawled."}</Empty>
          : (
            <>
              {more && <div className="py-1 text-center"><Button kind="quiet" onClick={() => { setFollow(false); void fetchLines({ before: lines[0]?.id }).then((page) => { setLines((old) => [...page.lines, ...old]); setMore(page.more); }); }}>Show older lines</Button></div>}
              <div className="relative" style={{ height: virtual.getTotalSize() }}>
                {virtual.getVirtualItems().map((item) => {
                  const line = lines[item.index] as LogLine;
                  return (
                    <div key={item.key} ref={virtual.measureElement} data-index={item.index} style={{ transform: `translateY(${item.start}px)` }} className="absolute inset-x-0 top-0 grid grid-cols-[84px_1fr] gap-x-3 py-0.5 sm:grid-cols-[84px_250px_1fr]">
                      <time dateTime={line.at} className="text-text-3">{clockTime(line.at)}</time>
                      <span className="truncate text-text-2 max-sm:col-start-2" title={line.site ?? undefined}>{line.site}</span>
                      <span className="wrap-any min-w-0 text-text-2 max-sm:col-start-2">
                        {LEVEL_WORD[line.level] && <span className={cx("mr-1.5", line.level === "error" ? "text-bad" : "text-warn")}>{LEVEL_WORD[line.level]}</span>}
                        {line.text}
                      </span>
                    </div>
                  );
                })}
              </div>
            </>
          )}
      </div>
    </Section>
  );
}

export function RunPage() {
  const { runId = "" } = useParams();
  const navigate = useNavigate();
  const { data, error, refetch } = useQuery({
    queryKey: ["run", runId],
    queryFn: () => ok(http.GET("/api/runs/{run_id}", { params: { path: { run_id: runId } } })),
  });
  const retry = useRunAction((run) => void navigate(`/runs/${run.run_id}`));
  useKeys({ Escape: () => void navigate("/runs") });
  const { data: overview } = useOverview();
  const run = data?.run;
  const facts: [string, ReactNode][] = run ? [
    ["Started", fullDate(run.started_at)],
    ["Duration", <Elapsed key="e" run={run} />],
    ["Started by", [run.requested_by, SOURCES[run.source] ?? run.source].filter(Boolean).join(", ")],
    ["Niches", run.niches.join(", ") || (["recrawl", "retry", "import"].includes(run.source) ? "Chosen sites" : "Not recorded")],
    ["Searches", run.searches_used ? `${num(run.searches_used)}${run.cost_usd ? `, ${money(run.cost_usd)}` : ""}` : "0"],
    ["Site limit", run.site_limit ? num(run.site_limit) : "None"],
    ["Run ID", <code key="c" className="font-mono text-meta">{run.run_id}</code>],
  ] : [];
  return (
    <div className="flex h-full flex-col">
      <Header
        title={run ? progressText(run) : "Run"}
        back={<Link to="/runs" aria-label="Back to Runs" className="press -ml-1.5 flex size-7 items-center justify-center rounded-control text-text-3 hover:bg-hover hover:text-text"><ArrowLeft size={15} /></Link>}
        aside={run && <RunStatus state={run.status} />}
      >
        {run && <RunControls run={run} />}
      </Header>
      <div className="min-h-0 flex-1 overflow-y-auto px-4 pt-2 pb-8 md:px-6">
        {!data ? (
          error ? (error instanceof ApiError && error.status === 404
            ? <Empty title="This run does not exist" action={<Link to="/runs" className="text-accent-text hover:underline">See all runs</Link>} />
            : <Failure what="This run" error={error} onRetry={() => void refetch()} />)
          : <div aria-busy className="flex flex-col gap-4"><Skeleton className="w-1/2" /><Skeleton className="w-1/3" /><Skeleton className="mt-6 h-64" /></div>
        ) : (
          <div className="flex max-w-5xl flex-col gap-8">
            <div>
              {run?.message && <Notice level={run.status === "failed" ? "error" : "warning"}>{run.message}</Notice>}
              <dl className="grid grid-cols-[96px_1fr] gap-x-3 gap-y-1 lg:grid-cols-[96px_1fr_96px_1fr]">
                {facts.map(([name, value]) => <div key={name} className="contents"><dt className="text-text-3">{name}</dt><dd className="wrap-any text-text">{value}</dd></div>)}
              </dl>
              {!!run?.total && <p className="mt-3"><Link to={`/sites?run_id=${encodeURIComponent(runId)}`} className="text-accent-text hover:underline">See the {count(run.total, "site")} of this run</Link></p>}
            </div>
            <NumbersOfRun run={data.run} />
            {data.run.can_stop && <Log key={runId} run={data.run} />}
            <div className="grid grid-cols-[minmax(0,1fr)] items-start gap-x-10 gap-y-8 empty:hidden lg:grid-cols-2">
            {data.failures.length > 0 && (
              <Causes
                title="Failures" causes={data.failures}
                note={data.retryable ? undefined : "None of these is worth trying again now."}
                action={data.retryable > 0 && !overview?.demo && (
                  <Button busy={retry.isPending} onClick={() => retry.mutate({ id: runId, action: "retry" })}>Retry {count(data.retryable, "temporary failure")}</Button>
                )}
              />
            )}
            {data.skipped.length > 0 && <Causes title="Skipped" causes={data.skipped} note="These sites do not allow a visit, or are not blogs we can check. They are not tried again." />}
            </div>
            {!data.run.can_stop && <Log key={runId} run={data.run} />}
          </div>
        )}
      </div>
    </div>
  );
}
