import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { http, type Label, ok, type SiteDetail } from "../api/client";
import { useOverview, useRefresh } from "../lib/data";
import { count, num } from "../lib/format";
import { useKeys } from "../lib/keys";
import { Button, ExternalLink, Input } from "../ui/basics";
import { Header } from "../ui/shell";
import { Empty, Failure, Skeleton } from "../ui/states";
import { LABEL_NAMES, LabelBadge } from "../ui/status";
import { toast } from "../ui/toasts";
import { Articles, GuidelineFacts, linkSummary, PolicySentence } from "./evidence";

type Step = { site: SiteDetail; label: Label | null }; // null = skipped
const CHOICES: [string, Label][] = [["1", "dofollow"], ["2", "nofollow"], ["3", "mixed"], ["4", "unknown"]];
const AHEAD = 6; // sites loaded in advance, so the next one is there at once

export function Review() {
  const client = useQueryClient();
  const refresh = useRefresh();
  const { data: overview } = useOverview();
  const [queue, setQueue] = useState<SiteDetail[]>([]);
  const [steps, setSteps] = useState<Step[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [note, setNote] = useState("");
  const seen = useRef(new Set<number>()); // decided or skipped in this window
  const saving = useRef(Promise.resolve()); // one save after the other, in the order of the keys
  const fetching = useRef(false);
  const noteField = useRef<HTMLInputElement>(null);

  const load = useCallback(async () => {
    if (fetching.current) return;
    fetching.current = true;
    try {
      const page = await ok(http.GET("/api/review", { params: { query: { limit: 20, skip: [...seen.current].slice(-500) } } }));
      setQueue((old) => {
        const have = new Set(old.map((s) => s.site.id));
        return [...old, ...page.sites.filter((s) => !have.has(s.site.id) && !seen.current.has(s.site.id))];
      });
      setError(null);
    } catch (problem) {
      setError(problem);
    } finally {
      fetching.current = false;
      setLoaded(true);
    }
  }, []);
  useEffect(() => void load(), [load]);

  const site = queue[0];
  const skipped = steps.filter((s) => s.label === null).length;
  const left = Math.max(overview?.review ?? 0, queue.length);

  const next = (label: Label | null) => {
    if (!site) return;
    const id = site.site.id;
    const text = note.trim();
    seen.current.add(id);
    setQueue((q) => q.slice(1));
    setSteps((s) => [...s, { site, label }]);
    setNote("");
    if (queue.length <= AHEAD) void saving.current.then(load);
    if (!label) return;
    client.setQueryData<typeof overview>(["overview"], (o) => o && { ...o, review: Math.max(0, o.review - 1) });
    saving.current = saving.current.then(async () => {
      try {
        await ok(http.POST("/api/sites/{site_id}/label", { params: { path: { site_id: id } }, body: { label, note: text || null } }));
      } catch (problem) {
        toast.failed(problem);
        seen.current.delete(id); // not saved: show it again
        setQueue((q) => [site, ...q]);
        setSteps((s) => s.filter((x) => x.site.site.id !== id));
      }
    });
  };
  const undo = () => {
    const last = steps.at(-1);
    if (!last) return;
    const id = last.site.site.id;
    setSteps((s) => s.slice(0, -1));
    setQueue((q) => [last.site, ...q]);
    seen.current.delete(id);
    if (!last.label) return;
    saving.current = saving.current.then(async () => {
      try {
        await ok(http.POST("/api/sites/{site_id}/label/undo", { params: { path: { site_id: id } } }));
        toast.done(`${last.site.site.domain}: label undone`);
      } catch (problem) {
        toast.failed(problem);
      }
      void refresh(["session", "overview"]);
    });
  };
  const again = () => {
    steps.filter((s) => !s.label).forEach((s) => seen.current.delete(s.site.site.id));
    setSteps((s) => s.filter((x) => x.label));
    setLoaded(false);
    void load();
  };
  useKeys({
    ...Object.fromEntries(CHOICES.map(([key, label]) => [key, () => next(label)])),
    s: () => next(null), z: undo, n: () => noteField.current?.focus(),
  });

  const p = site?.policy;
  return (
    <div className="flex h-full flex-col">
      <Header title="Review" aside={overview && left > 0 && <span className="text-text-3" role="status">{num(left)} left{skipped > 0 && `, ${num(skipped)} skipped`}</span>}>
        {steps.length > 0 && <Button kind="quiet" shortcut="Z" onClick={undo}>Undo</Button>}
      </Header>
      {!site || !p ? (
        <div className="min-h-0 flex-1 overflow-y-auto">
          {error && loaded ? <Failure what="The review list" error={error} onRetry={() => void load()} />
            : !loaded ? <div aria-busy className="grid gap-8 px-6 pt-4 lg:grid-cols-2">{[1, 2].map((k) => <div key={k} className="flex flex-col gap-3"><Skeleton className="w-1/3" /><Skeleton /><Skeleton className="w-4/5" /><Skeleton className="mt-4 h-24" /></div>)}</div>
            : skipped > 0 ? <Empty title="Only skipped sites are left" action={<Button onClick={again}>Show {count(skipped, "skipped site")}</Button>}>You decided everything else.</Empty>
            : <Empty title="Nothing to review" action={<Link to="/sites" className="text-accent-text hover:underline">Go to Sites</Link>}>Every label is clear. Doubtful ones will show up here after the next run.</Empty>}
        </div>
      ) : (
        <>
          <div key={site.site.id} className="min-h-0 flex-1 overflow-y-auto px-4 pt-1 pb-6 md:px-6">
            <div className="flex flex-wrap items-baseline gap-x-3 border-b border-line pb-3">
              <h2 className="wrap-any text-[15px] font-semibold">{site.site.domain}</h2>
              <span className="wrap-any text-text-3">{[site.site.site_name, site.site.niche ?? "No niche"].filter(Boolean).join(" · ")}</span>
              <ExternalLink url={`https://${site.site.domain}/`} className="text-meta">Open site</ExternalLink>
            </div>
            <div className="grid gap-x-10 gap-y-6 pt-4 lg:grid-cols-2">
              <section aria-label="What the site says" className="min-w-0">
                <h3 className="mb-2 font-medium text-text">What the site says</h3>
                <PolicySentence policy={p} />
                <div className="mt-4"><GuidelineFacts site={site} /></div>
              </section>
              <section aria-label="What its links show" className="min-w-0">
                <h3 className="mb-2 font-medium text-text">What its links show</h3>
                <p className="mb-1 text-text">{linkSummary(p)}</p>
                <Articles site={site} open />
              </section>
            </div>
          </div>
          <div className="shrink-0 border-t border-line px-4 py-3 md:px-6">
            <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
              <span className="text-text-3">Suggested</span>
              <LabelBadge label={p.auto_label ?? p.label} />
              <span className="text-text-3">{Math.round((p.auto_confidence ?? p.confidence) * 100)}% confidence.</span>
              <span className="wrap-any text-text-2 first-letter:uppercase inline-block">{p.why_doubtful}</span>
            </div>
            <div className="mt-3 flex flex-wrap items-center gap-2">
              {CHOICES.map(([key, label]) => <Button key={key} shortcut={key} onClick={() => next(label)}>{LABEL_NAMES[label]}</Button>)}
              <Button kind="quiet" shortcut="S" onClick={() => next(null)}>Skip</Button>
              <Input ref={noteField} aria-label="Note" placeholder="Note, optional (N)" value={note} maxLength={1000} onChange={(e) => setNote(e.target.value)}
                onKeyDown={(e) => { if (e.key === "Enter" || e.key === "Escape") e.currentTarget.blur(); }} className="ml-auto w-60 max-sm:w-full" />
            </div>
          </div>
        </>
      )}
    </div>
  );
}
