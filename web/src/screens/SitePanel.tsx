import { Ban, ChevronDown, RotateCw, Undo2, X } from "lucide-react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useEffect, useRef } from "react";
import { http, type Label, ok, type SiteDetail } from "../api/client";
import { useBulk, useRefresh, useSite } from "../lib/data";
import { ago, count, fullDate, short, shortDate } from "../lib/format";
import { valueName } from "../lib/filters";
import { Button, CopyButton, ExternalLink, IconButton } from "../ui/basics";
import { Menu, MenuItem } from "../ui/overlays";
import { Failure, Skeleton } from "../ui/states";
import { LABEL_NAMES, LabelBadge, SiteStatus, siteStatusName } from "../ui/status";
import { toast } from "../ui/toasts";
import { Articles, GuidelineFacts, linkSummary, PolicySentence } from "./evidence";
import { age, Amount, Row } from "./facts";

const LABELS = Object.keys(LABEL_NAMES) as Label[];

export function useLabel() {
  const client = useQueryClient();
  const refresh = useRefresh();
  return useMutation({
    mutationFn: ({ id, label, note }: { id: number; label: Label | null; note?: string }) => {
      const params = { params: { path: { site_id: id } } };
      return label
        ? ok(http.POST("/api/sites/{site_id}/label", { ...params, body: { label, note: note || null } }))
        : ok(http.POST("/api/sites/{site_id}/label/undo", params));
    },
    onSuccess: (site) => client.setQueryData(["site", site.site.id], site),
    onError: toast.failed,
    onSettled: () => refresh(["session", "site"]),
  });
}

function Part({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section aria-label={title} className="border-t border-line px-5 py-4">
      <h3 className="mb-2 font-medium text-text">{title}</h3>
      {children}
    </section>
  );
}

function LabelPart({ site }: { site: SiteDetail }) {
  const setLabel = useLabel();
  const p = site.policy;
  if (!p) {
    return (
      <div className="px-5 pb-4">
        <SiteStatus status={site.site.status} />
        <p className="wrap-any mt-1 text-text-3">{site.site.reason ?? "This site was not crawled yet, so it has no label."}</p>
      </div>
    );
  }
  const choose = (label: Label) =>
    setLabel.mutate({ id: site.site.id, label }, { onSuccess: () => toast.done(`Label set to ${LABEL_NAMES[label]}`) });
  return (
    <div className="px-5 pb-4">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <span className="text-[15px] font-medium"><LabelBadge label={p.label} byHand={p.manual_label !== null} /></span>
        {p.manual_label === null && <span className="text-text-3">{Math.round(p.confidence * 100)}% confidence</span>}
        <span className="ml-auto flex gap-1">
          {site.can_undo && (
            <Button kind="quiet" icon={<Undo2 size={13} />} busy={setLabel.isPending} onClick={() => setLabel.mutate({ id: site.site.id, label: null }, { onSuccess: () => toast.done("Label change undone") })}>Undo</Button>
          )}
          <Menu align="end" trigger={<Button busy={setLabel.isPending}>Set label <ChevronDown size={12} /></Button>}>
            {LABELS.map((l) => <MenuItem key={l} onSelect={() => choose(l)}><LabelBadge label={l} /></MenuItem>)}
          </Menu>
        </span>
      </div>
      <p className="wrap-any mt-2 text-text-2">{p.reason}</p>
      {p.why_doubtful && <p className="wrap-any mt-1 text-text-3">Doubtful: {p.why_doubtful}</p>}
      {p.note && <p className="wrap-any mt-1 text-text-3">Note: {p.note}</p>}
    </div>
  );
}

function NumbersPart({ numbers: n }: { numbers: SiteDetail["numbers"] }) {
  const asked = Boolean(n?.checked_at);
  return (
    <Part title="Traffic, backlinks and spam score">
      <dl className="flex flex-col gap-1">
        <Amount name="Link rank" value={n?.link_rank} asked={asked} />
        <Amount name="Linking sites" value={n?.linking_sites} asked={asked} />
        <Amount name="Backlinks" value={n?.backlinks} asked={asked} />
        <Amount name="Monthly traffic" value={n?.traffic} asked={asked} show={(v) => (v < 100 ? "< 100" : short(v))} />
        <Amount name="Google keywords" value={n?.keywords} asked={asked} />
        <Amount name="Spam score" value={n?.spam_score} asked={asked} show={(v) => `${v}%`} />
        <Row name="Domain age" missing={!n?.registered_on} exact={n?.registered_on ? `Registered ${shortDate(n.registered_on)}` : undefined}>
          {n?.registered_on ? age(n.registered_on) : n?.age_checked_at ? "No data" : "Not checked"}
        </Row>
      </dl>
    </Part>
  );
}

const CHANGE: Record<string, string> = {
  "label.set": "set the label", "label.undo": "undid the label", "label.conflict": "A new crawl disagreed",
  "site.set_niche": "changed the niche", "site.set_category": "changed the category",
  "site.shortlist": "added the site to the shortlist", "site.unshortlist": "took the site off the shortlist", "site.exclude": "excluded the site", "site.include": "included the site",
};
const labelOf = (v: Record<string, unknown> | null) => {
  const label = v?.label ?? v?.final_label ?? v?.manual_label;
  return typeof label === "string" ? (LABEL_NAMES[label as Label] ?? label) : null;
};

export function SitePanel({ id, onClose, focusOnOpen }: { id: number; onClose: () => void; focusOnOpen: boolean }) {
  const { data: site, error, refetch } = useSite(id);
  const bulk = useBulk();
  const title = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    if (focusOnOpen) title.current?.focus();
  }, [focusOnOpen]);

  const row = site?.site;
  const stale = row?.id !== id; // the previous site, until this one arrives
  const act = (action: "recrawl" | "exclude" | "include") => bulk.mutate({ action, selection: { ids: [id], without: [] } });

  return (
    <aside
      aria-label="Site details"
      className="slide-in absolute inset-y-0 right-0 z-20 flex w-full flex-col border-l border-line bg-panel sm:w-[400px] max-lg:shadow-pop lg:static lg:shrink-0 xl:w-[480px]"
    >
      <div className="flex items-start gap-2 px-5 pt-4 pb-3">
        <div className="min-w-0 flex-1">
          <h2 ref={title} tabIndex={-1} className="wrap-any text-[15px] leading-6 font-semibold outline-none">{row?.domain ?? "Loading…"}</h2>
          {row && (
            <p className="wrap-any line-clamp-2 text-meta text-text-3">
              {[row.site_name, row.niche ?? "No niche", site.language?.toUpperCase(), site.country].filter(Boolean).join(" · ")}
            </p>
          )}
          {row && <ExternalLink url={`https://${row.domain}/`} className="text-meta">Open site</ExternalLink>}
        </div>
        <IconButton label="Re-crawl. Uses no searches." disabled={bulk.isPending} onClick={() => act("recrawl")}><RotateCw size={14} /></IconButton>
        <IconButton label={row?.excluded ? "Include again" : "Exclude"} disabled={bulk.isPending} onClick={() => act(row?.excluded ? "include" : "exclude")}><Ban size={14} /></IconButton>
        <IconButton label="Close" tip={false} onClick={onClose}><X size={15} /></IconButton>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto" aria-busy={stale}>
        {error && !site ? (
          <Failure what="This site" error={error} onRetry={() => void refetch()} />
        ) : !site ? (
          <div className="flex flex-col gap-3 px-5 pt-2"><Skeleton className="w-1/3" /><Skeleton className="w-4/5" /><Skeleton className="w-3/5" /><Skeleton className="mt-6 h-20" /><Skeleton className="h-20" /></div>
        ) : (
          <div key={site.site.id}>
            <LabelPart site={site} />
            {site.policy && (
              <Part title="Evidence">
                <PolicySentence policy={site.policy} />
                <p className="mt-4 mb-1 text-text-3">{linkSummary(site.policy)}</p>
                <Articles site={site} />
              </Part>
            )}
            {site.site.status === "crawled" && <Part title="Guidelines"><GuidelineFacts site={site} /></Part>}
            {site.site.status === "crawled" && (
              <Part title="Contacts">
                {site.contacts.length === 0 && <p className="text-text-3">No contact was found.</p>}
                <ul className="flex flex-col gap-2">
                  {site.contacts.map((c) => (
                    <li key={`${c.type}${c.value}`} className="flex items-start gap-2">
                      <div className="min-w-0 flex-1">
                        <p className="wrap-any text-text">
                          {c.type === "email" ? c.value : <ExternalLink url={c.value} />}
                        </p>
                        <p className="text-meta text-text-3">
                          {{ email: "Email", form: "Contact form", social: "Social profile" }[c.type] ?? c.type}, found on <ExternalLink url={c.source_url} />
                        </p>
                      </div>
                      <CopyButton value={c.value} what={c.type === "email" ? "email" : "link"} />
                    </li>
                  ))}
                </ul>
              </Part>
            )}
            <NumbersPart numbers={site.numbers} />
            <Part title="History">
              <ul className="flex flex-col gap-2">
                {site.changes.map((c, i) => (
                  <li key={`c${i}`} className="flex justify-between gap-3">
                    <span className="wrap-any min-w-0 text-text-2">
                      {c.action === "label.conflict" ? CHANGE[c.action] : `${c.actor} ${CHANGE[c.action] ?? c.action}`}
                      {labelOf(c.new) && `: ${[labelOf(c.old), labelOf(c.new)].filter(Boolean).join(" → ")}`}
                      {c.action === "site.set_category" && `: ${valueName("category", String(c.new?.category ?? "none"))}`}
                      {c.action === "site.set_niche" && `: ${valueName("niche", String(c.new?.niche ?? "none"))}`}
                    </span>
                    <time dateTime={c.at} title={fullDate(c.at)} className="shrink-0 text-meta text-text-3">{ago(c.at)}</time>
                  </li>
                ))}
                {site.history.map((h) => (
                  <li key={h.run_id} className="flex justify-between gap-3">
                    <span className="wrap-any min-w-0 text-text-2">
                      {siteStatusName(h.outcome ?? "")}{h.pages > 0 && `, ${count(h.pages, "page")} read`}
                      {h.error && <span className="block text-text-3">{h.error}</span>}
                    </span>
                    <time dateTime={h.at} title={fullDate(h.at)} className="shrink-0 text-meta text-text-3">{ago(h.at)}</time>
                  </li>
                ))}
                <li className="flex justify-between gap-3"><span>Found</span><time dateTime={site.first_seen} title={fullDate(site.first_seen)} className="text-meta text-text-3">{ago(site.first_seen)}</time></li>
              </ul>
            </Part>
          </div>
        )}
      </div>
    </aside>
  );
}
