import { keepPreviousData, useMutation, useQuery } from "@tanstack/react-query";
import { Play } from "lucide-react";
import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { http, ok, type Run } from "../api/client";
import { useOverview, useRefresh, useSettings } from "../lib/data";
import { count, money, num } from "../lib/format";
import { overlay } from "../lib/store";
import { Button, Field, Input } from "../ui/basics";
import { Checkbox, Dialog } from "../ui/overlays";
import { Failure, Skeleton } from "../ui/states";
import { Notice } from "../ui/status";
import { toast } from "../ui/toasts";

function useSettled<T>(value: T, wait = 250) {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), wait);
    return () => clearTimeout(timer);
  }, [value, wait]);
  return settled;
}

const wholeNumber = (text: string, min: number, max: number) =>
  /^\d+$/.test(text) && Number(text) >= min && Number(text) <= max ? Number(text) : null;

function Form({ niches, usual }: { niches: string[]; usual: number }) {
  const navigate = useNavigate();
  const refresh = useRefresh();
  const [off, setOff] = useState<string[]>([]);
  const [pages, setPages] = useState(String(usual));
  const [limit, setLimit] = useState("");
  const chosen = niches.filter((n) => !off.includes(n));
  const pagesNumber = wholeNumber(pages, 0, 10);
  const limitNumber = limit.trim() ? wholeNumber(limit.trim(), 1, 100_000) : null;
  const pagesError = pagesNumber === null ? "A whole number from 0 to 10." : null;
  const limitError = limit.trim() && limitNumber === null ? "A whole number above 0, or leave it empty." : null;
  const valid = chosen.length > 0 && !pagesError && !limitError;
  const body = { niches: chosen, pages: pagesNumber ?? 0, site_limit: limitNumber };
  const wanted = useSettled(JSON.stringify(body));

  const estimate = useQuery({
    queryKey: ["estimate", wanted],
    queryFn: () => ok(http.POST("/api/runs/estimate", { body: JSON.parse(wanted) as typeof body })),
    enabled: valid,
    placeholderData: keepPreviousData,
    staleTime: 15_000,
  });
  const start = useMutation({
    mutationFn: () => ok(http.POST("/api/runs", { body })),
    onSuccess: (run: Run) => {
      toast.done("Run started");
      overlay.set(null);
      void navigate(`/runs/${run.run_id}`);
    },
    onError: toast.failed,
    onSettled: () => refresh(),
  });
  const e = estimate.data;
  const pending = estimate.isFetching || wanted !== JSON.stringify(body);
  const left = e && e.searches > 0 ? Math.min(e.budget_left, e.account_left ?? Infinity) : null;

  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        if (valid && e && !e.blocked && !pending) start.mutate();
      }}
      className="flex flex-col gap-4"
    >
      <fieldset>
        <legend className="mb-1 font-medium text-text">Niches</legend>
        <div className="grid grid-cols-2 gap-x-3">
          {niches.map((n) => (
            <Checkbox key={n} label={n} showLabel checked={!off.includes(n)} onChange={(on) => setOff(on ? off.filter((x) => x !== n) : [...off, n])} />
          ))}
        </div>
        {chosen.length === 0 && <p role="alert" className="text-meta text-bad">Choose at least one niche.</p>}
      </fieldset>
      <div className="grid grid-cols-2 gap-4">
        <Field label="Search pages per query" htmlFor="pages" error={pagesError} hint="0 = only crawl sites already found.">
          <Input id="pages" inputMode="numeric" value={pages} onChange={(x) => setPages(x.target.value)} />
        </Field>
        <Field label="Site limit" htmlFor="limit" error={limitError} hint="Empty = no limit.">
          <Input id="limit" inputMode="numeric" value={limit} placeholder="No limit" onChange={(x) => setLimit(x.target.value)} />
        </Field>
      </div>
      <div aria-live="polite" aria-busy={pending} className="border-t border-line pt-3">
        {estimate.error && !e ? (
          <Notice level="error">{estimate.error.message}</Notice>
        ) : (
          <dl className={pending ? "opacity-60" : undefined}>
            {([
              ["Searches this will use", e && (e.searches ? `up to ${num(e.searches)}${e.cost_usd ? ` (${money(e.cost_usd)})` : ""}` : "0")],
              ["Searches left", e && (left === null ? "Not needed" : num(left))],
              ["Sites already waiting", e && num(e.waiting_sites)],
            ] as const).map(([name, value]) => (
              <div key={name} className="flex h-6 items-center justify-between">
                <dt className="text-text-3">{name}</dt>
                <dd className="text-text">{value ?? (valid ? <Skeleton className="w-16" /> : "–")}</dd>
              </div>
            ))}
          </dl>
        )}
        {e && e.already_run > 0 && <p className="text-meta text-text-3">{count(e.already_run, "search", "searches")} from earlier this month will not be repeated.</p>}
        {e?.blocked && <Notice level="error">{e.blocked}</Notice>}
      </div>
      <div className="flex justify-end gap-2">
        <Button onClick={() => overlay.set(null)}>Cancel</Button>
        <Button kind="primary" type="submit" icon={<Play size={13} />} busy={start.isPending} disabled={!valid || !e || Boolean(e.blocked) || pending}>Start run</Button>
      </div>
    </form>
  );
}

export function StartRunDialog() {
  const open = overlay.use() === "start";
  const settings = useSettings();
  const { data: overview } = useOverview();
  return (
    <Dialog open={open} onClose={() => overlay.set(null)} title="Start run" description="Searches for new sites, then crawls every site that is waiting." width={480}>
      {overview?.demo ? (
        <Notice level="warning">This is demo data. Runs are switched off here.</Notice>
      ) : settings.data ? (
        <Form niches={settings.data.config.niches} usual={Number(settings.data.config.search.max_pages)} />
      ) : settings.error ? (
        <Failure what="The settings" error={settings.error} onRetry={() => void settings.refetch()} />
      ) : (
        <div className="flex flex-col gap-3"><Skeleton /><Skeleton className="w-2/3" /><Skeleton className="h-8" /></div>
      )}
    </Dialog>
  );
}
