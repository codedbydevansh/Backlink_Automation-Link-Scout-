import { ChevronRight, Play } from "lucide-react";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import type { Overview as Data, Run } from "../api/client";
import { useOverview } from "../lib/data";
import { ago, count, duration, num } from "../lib/format";
import { STAGES } from "../lib/filters";
import { overlay } from "../lib/store";
import { Bar, Button, Section } from "../ui/basics";
import { Header } from "../ui/shell";
import { Empty, Failure, Skeleton } from "../ui/states";
import { Notice, RunStatus } from "../ui/status";
import { RunControls } from "./RunControls";

/** The time since the start keeps moving between two updates. */
export function Elapsed({ run }: { run: Run }) {
  const moving = ["queued", "running", "pausing", "stopping"].includes(run.status);
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    if (!moving) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [moving]);
  const seconds = moving ? (now - new Date(run.started_at).getTime()) / 1000 : run.seconds;
  return <>{duration(Math.max(0, seconds))}</>;
}

export function progressText(run: Run): string {
  if (run.phase === "discovery" && run.can_stop) {
    return `Searching: ${num(run.searches_used)} of up to ${count(run.searches_planned, "search", "searches")}`;
  }
  if (!run.total) return "No sites to crawl";
  return run.finished === run.total ? count(run.total, "site") : `${num(run.finished)} of ${count(run.total, "site")}`;
}

function CurrentRun({ run, active }: { run: Run; active: boolean }) {
  const outcome = [[run.crawled, "stored"], [run.skipped, "skipped"], [run.failed, "failed"]] as const;
  return (
    <section aria-label={active ? "Current run" : "Last run"}>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <h2 className="font-medium text-text">{active ? "Current run" : "Last run"}</h2>
        <RunStatus state={run.status} />
        <span className="text-text-3">
          <Elapsed run={run} />{!active && run.finished_at && `, ended ${ago(run.finished_at).toLowerCase()}`}
        </span>
        <span className="ml-auto flex flex-wrap items-center gap-2">
          <Link to={`/runs/${run.run_id}`} className="press flex h-7 items-center rounded-control px-2 text-text-3 hover:bg-hover hover:text-text">Open run<ChevronRight size={13} aria-hidden /></Link>
          {(active || run.can_resume) && <RunControls run={run} />}
          {!active && <Button kind="primary" icon={<Play size={13} />} onClick={() => overlay.set("start")}>Start run</Button>}
        </span>
      </div>
      <p className="mt-2 text-title font-semibold text-text">{progressText(run)}</p>
      {active && <div className="mt-3"><Bar share={run.total ? run.finished / run.total : 0} label="Sites finished" /></div>}
      <p className="wrap-any mt-2 min-h-5 text-text-3">
        {active && run.crawling.length > 0
          ? <>Crawling now: <span className="text-text-2">{run.crawling.slice(0, 4).join(", ")}{run.crawling.length > 4 && ` and ${run.crawling.length - 4} more`}</span></>
          : outcome.filter(([n]) => n > 0).map(([n, word]) => `${num(n)} ${word}`).join(", ")}
      </p>
    </section>
  );
}

function Pipeline({ counts }: { counts: Data["pipeline"] }) {
  return (
    <Section title="Pipeline">
      <ul className="-mx-3 grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-7">
        {Object.entries(STAGES).map(([key, name]) => (
          <li key={key}>
            <Link to={key === "discovered" ? "/sites" : `/sites?stage=${key}`} className="press block rounded-control px-3 py-2 hover:bg-hover">
              <span className="block text-meta text-text-3">{name}</span>
              <span className="block text-[17px] leading-6 font-medium text-text">{num(counts[key] ?? 0)}</span>
            </Link>
          </li>
        ))}
      </ul>
    </Section>
  );
}

const LABEL_COLUMNS = [["dofollow", "Dofollow"], ["mixed", "Mixed"], ["nofollow", "Nofollow"], ["unknown", "Unknown"]] as const;

function Results({ rows }: { rows: Data["results"] }) {
  return (
    <Section title="Labels by niche">
      <div className="overflow-x-auto">
        <table className="w-full min-w-[520px] table-fixed border-collapse">
          <thead>
            <tr className="h-8 border-b border-line text-left text-meta text-text-3">
              <th scope="col" className="w-[30%] font-normal">Niche</th>
              {LABEL_COLUMNS.map(([k, name]) => <th key={k} scope="col" className="pr-6 text-right font-normal">{name}</th>)}
              <th scope="col" className="text-right font-normal">Sites</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.niche} className="h-11 border-b border-line/50">
                <th scope="row" className="truncate pr-4 text-left font-medium text-text" title={r.niche}>
                  <Link className="hover:underline" to={`/sites?niche=${encodeURIComponent(r.niche === "(none)" ? "none" : r.niche)}`}>{r.niche === "(none)" ? "No niche" : r.niche}</Link>
                </th>
                {LABEL_COLUMNS.map(([k]) => (
                  <td key={k} className="pr-6 text-right text-text-2">
                    {num(r[k])}
                    <div className="mt-1"><Bar share={r.total ? r[k] / r.total : 0} /></div>
                  </td>
                ))}
                <td className="text-right text-text">{num(r.total)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Section>
  );
}

function Loading() {
  return (
    <div aria-busy className="flex flex-col gap-8">
      <div><Skeleton className="w-40" /><Skeleton className="mt-5 h-5 w-52" /><Skeleton className="mt-5 w-72" /></div>
      <div className="grid grid-cols-2 gap-4 sm:grid-cols-4 lg:grid-cols-7">{Object.keys(STAGES).map((k) => <Skeleton key={k} className="h-11" />)}</div>
      <div className="flex flex-col gap-4">{[1, 2, 3].map((k) => <Skeleton key={k} className="h-7" />)}</div>
    </div>
  );
}

export function Overview() {
  const { data, error, refetch } = useOverview();
  return (
    <div className="flex h-full flex-col">
      <Header title="Overview" />
      <div className="min-h-0 flex-1 overflow-y-auto px-4 pt-2 pb-8 md:px-6">
        <div className="flex max-w-5xl flex-col gap-8">
          {!data ? (error ? <Failure what="The overview" error={error} onRetry={() => void refetch()} /> : <Loading />) : (
            <>
              {data.run ? <CurrentRun run={data.run} active={data.active} /> : (
                <Empty title="No run yet" action={<Button kind="primary" icon={<Play size={13} />} onClick={() => overlay.set("start")}>Start run</Button>}>
                  A run searches for guest post sites in your niches and checks how they link.
                </Empty>
              )}
              {data.attention.length > 0 && (
                <Section title="Needs attention">
                  <ul className="border-t border-line">
                    {data.attention.map((a) => (
                      <li key={a.text} className="border-b border-line/50">
                        <Notice level={a.level} action={a.href ? <Link to={a.href} className="press -my-1 flex h-7 shrink-0 items-center rounded-control px-2 text-accent-text hover:bg-hover">{a.action}</Link> : undefined}>{a.text}</Notice>
                      </li>
                    ))}
                  </ul>
                </Section>
              )}
              <Pipeline counts={data.pipeline} />
              {data.results.length > 0 && <Results rows={data.results} />}
            </>
          )}
        </div>
      </div>
    </div>
  );
}
