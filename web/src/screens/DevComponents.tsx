import { Play } from "lucide-react";
import { type ReactNode, useState } from "react";
import type { Label, RunState } from "../api/client";
import { Bar, Button, Chip, CopyButton, ExternalLink, Field, IconButton, Input, Kbd, Section } from "../ui/basics";
import { Checkbox, Dialog, Menu, MenuCheck, MenuItem, MenuLine, SubMenu, Switch } from "../ui/overlays";
import { Empty, Failure, Skeleton } from "../ui/states";
import { LabelBadge, Notice, RunStatus, SiteStatus } from "../ui/status";
import { toast } from "../ui/toasts";

const COLORS = ["bg", "panel", "hover", "selected", "popover", "line", "line-strong", "text", "text-2", "text-3", "text-off", "accent", "accent-hover", "accent-text", "good", "warn", "bad"];
const Row = ({ children }: { children: ReactNode }) => <div className="flex flex-wrap items-center gap-3">{children}</div>;

/** Only in development: every base component in every state. */
export function DevComponents() {
  const [on, setOn] = useState(true);
  const [open, setOpen] = useState(false);
  return (
    <div className="flex h-full flex-col gap-8 overflow-y-auto p-6">
      <h1 className="text-title font-semibold">Components</h1>
      <Section title="Colours">
        <div className="grid grid-cols-[repeat(auto-fill,minmax(120px,1fr))] gap-3">
          {COLORS.map((c) => (
            <div key={c}>
              <div className="h-10 rounded-control border border-line-strong" style={{ background: `var(--${c})` }} />
              <span className="text-meta text-text-3">{c}</span>
            </div>
          ))}
        </div>
      </Section>
      <Section title="Type">
        <p className="text-title font-semibold text-text">Page title 20 / 600</p>
        <p className="font-medium text-text">Heading 13 / 500</p>
        <p>Text 13 / 400 with numbers 1,234,567.89</p>
        <p className="text-meta text-text-3">Meta 12 / 400</p>
        <p className="font-mono text-meta">demo-run-6 rel="nofollow ugc"</p>
      </Section>
      <Section title="Buttons">
        <Row>
          <Button kind="primary" icon={<Play size={13} />}>Start run</Button>
          <Button>Pause</Button>
          <Button kind="quiet">Discard</Button>
          <Button kind="danger">Stop</Button>
          <Button busy>Pausing…</Button>
          <Button kind="primary" disabled>Start run</Button>
          <Button shortcut="1">Dofollow</Button>
          <IconButton label="Example"><Play size={14} /></IconButton>
          <CopyButton value="x" what="email" />
          <Kbd>Ctrl K</Kbd>
        </Row>
      </Section>
      <Section title="Fields">
        <div className="grid max-w-xl gap-4 sm:grid-cols-2">
          <Field label="Pages per query" htmlFor="a" hint="Each page is one paid search."><Input id="a" defaultValue="3" /></Field>
          <Field label="Shortest delay" htmlFor="b" error="Cannot be below 2 seconds."><Input id="b" defaultValue="0" /></Field>
        </div>
        <div className="mt-3"><Row>
          <Checkbox checked={on} onChange={setOn} label="Web development" showLabel />
          <Checkbox checked="indeterminate" onChange={() => {}} label="Some" showLabel />
          <Checkbox checked={false} onChange={() => {}} label="Off" showLabel />
          <Switch id="s" checked={on} onChange={setOn} /><label htmlFor="s">Schedule</label>
        </Row></div>
      </Section>
      <Section title="Status">
        <Row>{(["dofollow", "mixed", "nofollow", "unknown"] as Label[]).map((l) => <LabelBadge key={l} label={l} />)}<LabelBadge label="dofollow" byHand /><LabelBadge label={null} /></Row>
        <div className="mt-3"><Row>{(["queued", "running", "pausing", "paused", "stopping", "stopped", "completed", "failed"] as RunState[]).map((s) => <RunStatus key={s} state={s} />)}</Row></div>
        <div className="mt-3"><Row>{["new", "crawled", "skipped", "blocked", "failed"].map((s) => <SiteStatus key={s} status={s} />)}</Row></div>
        <Notice level="warning" action={<Button kind="quiet">Review</Button>}>12 sites need your decision.</Notice>
        <Notice level="error">No worker is online.</Notice>
      </Section>
      <Section title="Filters, menus, dialogs">
        <Row>
          <Chip name="Label" value="dofollow, mixed" onRemove={() => {}} />
          <Menu trigger={<Button>Filter</Button>}>
            <SubMenu label="Label"><MenuCheck checked={on} onChange={setOn} count="120">Dofollow</MenuCheck><MenuCheck checked={false} onChange={() => {}}>Mixed</MenuCheck></SubMenu>
            <MenuLine />
            <MenuItem onSelect={() => {}}>Save this view</MenuItem>
            <MenuItem danger onSelect={() => {}}>Exclude</MenuItem>
          </Menu>
          <Button onClick={() => setOpen(true)}>Open dialog</Button>
          <Button onClick={() => toast.done("Run started", { label: "Undo", run: () => {} })}>Show message</Button>
          <Button onClick={() => toast.failed(new Error("The database is not reachable."))}>Show problem</Button>
          <ExternalLink url="https://example.com/write-for-us" />
          <ExternalLink url="javascript:alert(1)" />
        </Row>
        <Dialog open={open} onClose={() => setOpen(false)} title="Stop this run?" description="Workers stop after the page they are on. Finished sites are kept." footer={<><Button onClick={() => setOpen(false)}>Keep running</Button><Button kind="danger" onClick={() => setOpen(false)}>Stop run</Button></>} />
      </Section>
      <Section title="Progress and loading">
        <div className="flex max-w-md flex-col gap-3"><Bar share={0.32} label="Progress" /><Skeleton className="w-2/3" /><Skeleton className="w-1/2" /></div>
      </Section>
      <div className="grid gap-4 md:grid-cols-2">
        <Empty title="No sites match" action={<Button>Clear filters</Button>}>Remove a filter to see more.</Empty>
        <Failure what="Sites" error={new Error("The database is not reachable.")} onRetry={() => {}} />
      </div>
    </div>
  );
}
