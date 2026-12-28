import { useMutation } from "@tanstack/react-query";
import { Plus, Upload, X } from "lucide-react";
import { type ReactNode, useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { http, ok, type SeedPreview, type SettingsOut } from "../api/client";
import { useLogout, useOverview, useRefresh, useSession, useSettings } from "../lib/data";
import { count, money, num } from "../lib/format";
import { setTheme, theme, THEMES, type Theme } from "../lib/theme";
import { Button, Field, Input } from "../ui/basics";
import { Checkbox, Switch } from "../ui/overlays";
import { Header } from "../ui/shell";
import { Failure, Skeleton } from "../ui/states";
import { Notice } from "../ui/status";
import { toast } from "../ui/toasts";

type Config = SettingsOut["config"];
type ListName = "niches" | "footprints" | "blocklist";

function Group({ title, hint, children }: { title: string; hint?: ReactNode; children: ReactNode }) {
  return (
    <section aria-label={title} className="grid gap-x-10 gap-y-3 border-t border-line max-w-5xl py-6 first:border-t-0 first:pt-2 lg:grid-cols-[220px_1fr]">
      <div>
        <h2 className="font-medium text-text">{title}</h2>
        {hint && <p className="mt-1 max-w-80 text-text-3">{hint}</p>}
      </div>
      <div className="flex min-w-0 max-w-xl flex-col gap-4">{children}</div>
    </section>
  );
}

function ListEditor({ name, one, values, onChange, placeholder }: { name: string; one: string; values: string[]; onChange: (v: string[]) => void; placeholder: string }) {
  const [text, setText] = useState("");
  const add = () => {
    const fresh = text.split(/[\n,]/).map((t) => t.trim()).filter((t) => t && !values.includes(t));
    if (fresh.length) onChange([...values, ...new Set(fresh)]);
    setText("");
  };
  return (
    <div>
      <ul aria-label={name} className="mb-2 flex flex-wrap gap-1.5">
        {values.map((v) => (
          <li key={v} className="inline-flex min-h-6 max-w-full items-center rounded-control border border-line bg-hover pl-2 text-text">
            <span className="wrap-any min-w-0">{v}</span>
            <button type="button" aria-label={`Remove ${v}`} onClick={() => onChange(values.filter((x) => x !== v))} className="press ml-1 flex w-6 shrink-0 items-center justify-center self-stretch rounded-r-control text-text-3 hover:bg-selected hover:text-text"><X size={12} /></button>
          </li>
        ))}
        {!values.length && <li className="text-text-3">None</li>}
      </ul>
      <div className="flex gap-2">
        <Input aria-label={`New ${one}`} placeholder={placeholder} value={text} onChange={(e) => setText(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); add(); } }} />
        <Button className="h-8" icon={<Plus size={13} />} disabled={!text.trim()} onClick={add}>Add</Button>
      </div>
    </div>
  );
}

/** Applies at once, and is not part of "Save changes": it belongs to this browser. */
function ThemeChoice() {
  const now = theme.use();
  return (
    <fieldset>
      <legend className="sr-only">Theme</legend>
      <div className="inline-flex rounded-control border border-line-strong p-0.5">
        {(Object.keys(THEMES) as Theme[]).map((t) => (
          <label key={t} className="press flex h-7 items-center rounded-[4px] px-3 font-medium text-text-3 hover:text-text has-checked:bg-selected has-checked:text-text has-focus-visible:outline-2 has-focus-visible:outline-accent-text">
            <input type="radio" name="theme" value={t} checked={now === t} onChange={() => setTheme(t)} className="sr-only" />
            {THEMES[t]}
          </label>
        ))}
      </div>
    </fieldset>
  );
}

const NUMBERS = [
  ["search", "monthly_budget", "Searches per month", "A run that needs more is refused."],
  ["search", "daily_budget", "Searches per day", "Empty = no daily limit. A run stops searching there; one on another day goes on."],
  ["search", "max_pages", "Pages per query", "Used as the start value for a new run."],
  ["crawl", "min_delay", "Shortest delay, seconds", "Between two pages of one site. Not below 2."],
  ["crawl", "max_delay", "Longest delay, seconds", "The real delay is picked between the two."],
  ["crawl", "max_pages_per_site", "Pages per site", "The crawler never reads more than this."],
  ["crawl", "sample_articles", "Articles to check", "More articles give surer labels."],
  ["crawl", "max_retries", "Tries for a failing page", "Only for temporary problems."],
  ["crawl", "recrawl_after_days", "Days until a site is old", "After that, a run may crawl it again."],
] as const;
const MAY_BE_EMPTY = ["search.daily_budget"];

const TYPES = ["text/csv", "application/vnd.ms-excel", "text/plain", ""];
const RESULT: Record<string, string> = { new: "New", known: "Already known", blocked: "On the blocklist", invalid: "Not a web address", duplicates: "Twice in the file" };

function Seeds() {
  const input = useRef<HTMLInputElement>(null);
  const refresh = useRefresh();
  const [file, setFile] = useState<{ name: string; text: string } | null>(null);
  const [preview, setPreview] = useState<SeedPreview | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [wanted, setWanted] = useState(true);
  const [numbers, setNumbers] = useState(false); // costs money: never on by itself
  const navigate = useNavigate();
  const { data: overview } = useOverview();
  const demo = overview?.demo ?? false;
  const crawl = wanted && !demo;
  const sent = (text: string) => ({ body: text, bodySerializer: (b: unknown) => b as string, headers: { "content-type": "text/csv" } });
  const reset = () => { setFile(null); setPreview(null); setProblem(null); setNumbers(false); if (input.current) input.current.value = ""; };
  const choose = async (chosen: File | undefined) => {
    if (!chosen) return;
    reset();
    if (chosen.size > 1024 * 1024) return setProblem("The file is larger than 1 MB.");
    if (!TYPES.includes(chosen.type) || !/\.(csv|txt)$/i.test(chosen.name)) return setProblem("Please choose a CSV file.");
    const text = await chosen.text();
    try {
      setPreview(await ok(http.POST("/api/settings/seeds/preview", sent(text))));
      setFile({ name: chosen.name, text });
    } catch (error) {
      setProblem((error as Error).message);
    }
  };
  const save = useMutation({
    mutationFn: () => ok(http.POST("/api/settings/seeds", { ...sent(file?.text ?? ""), params: { query: { crawl, numbers_max_usd: crawl && numbers ? (preview?.numbers_usd ?? undefined) : undefined } } })),
    onSuccess: (r) => {
      const waiting = r.run_id ? r.new - r.crawling : 0;
      toast.done(`${count(r.new, "site")} imported${r.run_id ? `, ${num(r.crawling)} being crawled` : ""}${waiting ? `. ${num(waiting)} wait: the active run has a site limit` : ""}`);
      reset();
      if (r.run_id) void navigate(`/runs/${r.run_id}`);
    },
    onError: toast.failed,
    onSettled: () => refresh(),
  });
  return (
    <>
      <div onDragOver={(e) => e.preventDefault()} onDrop={(e) => { e.preventDefault(); void choose(e.dataTransfer.files[0]); }} className="flex flex-wrap items-center gap-3 rounded-panel border border-dashed border-line-strong px-4 py-3">
        <Button icon={<Upload size={13} />} onClick={() => input.current?.click()}>Choose CSV file</Button>
        <span className="text-text-3">or drop it here. Up to 1 MB.</span>
        <input ref={input} type="file" accept=".csv,.txt,text/csv" aria-label="CSV file with sites" className="sr-only" tabIndex={-1} onChange={(e) => void choose(e.target.files?.[0])} />
      </div>
      {problem && <Notice level="error">{problem}</Notice>}
      {preview && file && (
        <div>
          <p className="wrap-any text-text">{file.name}: {(["new", "known", "blocked", "invalid", "duplicates"] as const).filter((k) => preview[k]).map((k) => `${num(preview[k])} ${(RESULT[k] ?? k).toLowerCase()}`).join(", ") || "no rows"}</p>
          <div className="mt-2 max-h-60 overflow-auto border-y border-line">
            <table className="w-full table-fixed text-left">
              <thead className="sticky top-0 bg-panel text-meta text-text-3"><tr className="h-8"><th scope="col" className="font-normal">In the file</th><th scope="col" className="font-normal">Niche</th><th scope="col" className="font-normal">Result</th></tr></thead>
              <tbody>{preview.sample.map((r, i) => <tr key={i} className="h-7 border-t border-line/50"><td className="truncate pr-3 text-text">{r.input}</td><td className="truncate pr-3">{r.niche || "–"}</td><td className="text-text-3">{RESULT[r.result ?? ""]}</td></tr>)}</tbody>
            </table>
          </div>
          {preview.total > preview.sample.length && <p className="mt-1 text-meta text-text-3">The first {preview.sample.length} of {num(preview.total)} rows.</p>}
          {!demo && preview.new > 0 && (
            <div className="mt-3">
              <Checkbox label="Crawl the new sites straight away" showLabel checked={wanted} onChange={setWanted} />
              <p className="text-meta text-text-3">{wanted ? "Only the new sites of this file. Uses no searches." : "They wait until you start a run."}</p>
              {wanted && preview.numbers_usd != null && (
                <div className="mt-2">
                  <Checkbox label="Then get traffic, backlinks and spam score" showLabel checked={numbers} onChange={setNumbers} />
                  <p className="text-meta text-text-3">{numbers ? `Costs at most ${money(preview.numbers_usd)} at DataForSEO. Only sites that take guest posts are paid for.` : "Or later, with the button on the run's page or in Marketplace."}</p>
                </div>
              )}
            </div>
          )}
          <div className="mt-3 flex gap-2">
            <Button busy={save.isPending} disabled={!preview.new} onClick={() => save.mutate()}>Import {count(preview.new, "new site")}{crawl && preview.new > 0 ? " and crawl" : ""}</Button>
            <Button kind="quiet" onClick={reset}>Cancel</Button>
          </div>
        </div>
      )}
    </>
  );
}

/** The schedule is in UTC; nobody should have to convert that in their head. */
function localTime(utc: string) {
  const [h, m] = utc.split(":").map(Number);
  if (h === undefined || m === undefined || Number.isNaN(h + m)) return undefined;
  const at = new Date();
  at.setUTCHours(h, m, 0, 0);
  return `That is ${at.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" })} for you.`;
}

const flat = (c: Config, name: string) => ({
  name, niches: c.niches, footprints: c.footprints, blocklist: c.blocklist,
  ...Object.fromEntries(NUMBERS.map(([s, k]) => [`${s}.${k}`, String(c[s][k] ?? "")])),
  "schedule.enabled": Boolean(c.schedule.enabled), "schedule.run_at": String(c.schedule.run_at),
}) as Record<string, string | string[] | boolean>;

function Form({ saved }: { saved: SettingsOut }) {
  const refresh = useRefresh();
  const { data: overview } = useOverview();
  const { data: session } = useSession();
  const logout = useLogout();
  const start = flat(saved.config, saved.name);
  const [draft, setDraft] = useState(start);
  const [basis, setBasis] = useState(JSON.stringify(start));
  // saved elsewhere, and nothing changed here: show the new values
  useEffect(() => {
    const now = JSON.stringify(start);
    if (now !== basis && JSON.stringify(draft) === basis) { setDraft(start); }
    if (now !== basis) setBasis(now);
  }, [basis, draft, start]);
  const set = (key: string, value: string | string[] | boolean) => setDraft((d) => ({ ...d, [key]: value }));
  const changed = Object.keys(draft).filter((k) => JSON.stringify(draft[k]) !== JSON.stringify(start[k]));
  const empty = (key: string) => MAY_BE_EMPTY.includes(key) && !String(draft[key]).trim();
  const wrong = (key: string) => (empty(key) || /^\d+(\.\d+)?$/.test(String(draft[key]).trim()) ? null : "Please enter a number.");
  const bad = NUMBERS.some(([s, k]) => wrong(`${s}.${k}`)) || !(draft.niches as string[]).length || !(draft.footprints as string[]).length || !String(draft.name).trim();

  const save = useMutation({
    mutationFn: () => {
      const changes: Record<string, unknown> = {};
      for (const key of changed) {
        if (key === "name") continue;
        const [section, field] = key.split(".") as [string, string | undefined];
        if (!field) changes[section] = draft[key];
        else changes[section] = { ...(changes[section] as object | undefined), [field]: key.startsWith("schedule") ? draft[key] : empty(key) ? null : Number(draft[key]) };
      }
      return ok(http.PUT("/api/settings", { body: { changes, name: changed.includes("name") ? String(draft.name).trim() : null } }));
    },
    onSuccess: async (now) => {
      setDraft(flat(now.config, now.name));
      toast.done("Settings saved");
    },
    onError: toast.failed,
    onSettled: () => refresh(),
  });
  const list = (key: ListName, name: string, one: string, placeholder: string) => (
    <ListEditor name={name} one={one} values={draft[key] as string[]} onChange={(v) => set(key, v)} placeholder={placeholder} />
  );
  const numbers = (section: string) => (
    <div className="grid gap-4 sm:grid-cols-2">
      {NUMBERS.filter(([s]) => s === section).map(([s, k, name, hint]) => {
        const id = `${s}.${k}`;
        return <Field key={id} htmlFor={id} label={name} hint={hint} error={wrong(id)}><Input id={id} inputMode="decimal" value={String(draft[id])} onChange={(e) => set(id, e.target.value)} /></Field>;
      })}
    </div>
  );

  return (
    <>
      <div className="min-h-0 flex-1 overflow-y-auto px-4 pb-10 md:px-6">
        <Group title="You" hint="Saved with every label you set and every run you start.">
          <Field label="Your name" htmlFor="name" error={String(draft.name).trim() ? null : "Please enter a name."}><Input id="name" className="max-w-72" maxLength={100} value={String(draft.name)} onChange={(e) => set("name", e.target.value)} /></Field>
          {session?.login_required && <div><Button busy={logout.isPending} onClick={() => logout.mutate()}>Sign out</Button></div>}
        </Group>
        <Group title="Theme" hint="For this browser only. System follows your computer's setting."><ThemeChoice /></Group>
        <Group title="Search" hint={overview?.search.configured ? `${overview.search.left === null ? "" : `The account can pay for ${num(overview.search.left)} searches. `}${num(overview.search.budget_left)} left in this month's budget.` : "Every page of results is one paid search."}>{numbers("search")}</Group>
        <Group title="Niches" hint="The topics to search for.">{list("niches", "Niches", "niche", "For example: home design")}</Group>
        <Group title="Footprints" hint="Phrases that guest post pages use. Each one is searched together with each niche.">{list("footprints", "Footprints", "footprint", "For example: write for us")}</Group>
        <Group title="Blocklist" hint="Domains that are never visited, with all their subdomains.">{list("blocklist", "Blocklist", "blocked domain", "example.com")}</Group>
        <Group title="Add your own sites" hint="A CSV file with a column named domain or url, and optionally niche. New sites are crawled as soon as you import them."><Seeds /></Group>
        <Group title="Crawling" hint="robots.txt is always followed. That cannot be switched off.">{numbers("crawl")}</Group>
        <Group title="Schedule" hint="Starts one run a day by itself, within the search budget. The scheduler service must be running.">
          <div className="flex items-center gap-2"><Switch id="schedule" checked={draft["schedule.enabled"] as boolean} onChange={(on) => set("schedule.enabled", on)} /><label htmlFor="schedule" className="text-text">Run every day</label></div>
          <Field label="Time (UTC)" htmlFor="run_at" hint={localTime(String(draft["schedule.run_at"]))}><Input id="run_at" type="time" className="max-w-32" disabled={!draft["schedule.enabled"]} value={String(draft["schedule.run_at"])} onChange={(e) => set("schedule.run_at", e.target.value)} /></Field>
        </Group>
        <Group title="Keys" hint="Keys live in the .env file on the server. They are never sent to this page.">
          <dl>
            {saved.keys.map((k) => (
              <div key={k.name} className="flex min-h-9 items-center justify-between gap-4 border-b border-line/50 py-1.5">
                <dt><span className="text-text">{k.name}</span><span className="block text-meta text-text-3">{k.note}</span></dt>
                <dd className={k.configured ? "text-text-2" : "text-text-3"}>{k.configured ? "Configured" : "Missing"}</dd>
              </div>
            ))}
          </dl>
        </Group>
      </div>
      {changed.length > 0 && (
        <div className="flex min-h-12 shrink-0 flex-wrap items-center justify-end gap-2 border-t border-line px-4 py-2 md:px-6">
          <span className="mr-auto text-text-2" role="status">{count(changed.length, "unsaved change")}</span>
          <Button kind="quiet" onClick={() => setDraft(start)}>Discard</Button>
          <Button kind="primary" busy={save.isPending} disabled={bad} onClick={() => save.mutate()}>Save changes</Button>
        </div>
      )}
    </>
  );
}

export function Settings() {
  const { data, error, refetch } = useSettings();
  return (
    <div className="flex h-full flex-col">
      <Header title="Settings" />
      {data ? <Form saved={data} /> : error ? <Failure what="The settings" error={error} onRetry={() => void refetch()} /> : (
        <div aria-busy className="flex flex-col gap-10 px-6 pt-4">{[1, 2, 3].map((k) => <div key={k} className="grid gap-10 lg:grid-cols-[220px_1fr]"><Skeleton className="w-24" /><Skeleton className="h-16 max-w-xl" /></div>)}</div>
      )}
    </div>
  );
}
