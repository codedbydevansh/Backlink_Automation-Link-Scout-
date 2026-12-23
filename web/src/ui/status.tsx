import { Ban, Check, CircleDashed, CircleSlash, Clock, Loader, Pause, Square, TriangleAlert, X } from "lucide-react";
import type { ReactNode } from "react";
import type { Label, RunState } from "../api/client";
import { cx } from "../lib/cx";

/** Each label has its own shape, not only its own colour. */
function LabelMark({ label }: { label: Label }) {
  const ring = <circle cx="6" cy="6" r="4.25" fill="none" stroke="currentColor" strokeWidth="1.5" />;
  const marks: Record<Label, [string, ReactNode]> = {
    dofollow: ["text-good", <circle cx="6" cy="6" r="5" fill="currentColor" />],
    mixed: ["text-warn", <>{ring}<path d="M6 1.5a4.5 4.5 0 0 1 0 9z" fill="currentColor" /></>],
    nofollow: ["text-text-3", ring],
    unknown: ["text-text-3", <circle cx="6" cy="6" r="4.25" fill="none" stroke="currentColor" strokeWidth="1.5" strokeDasharray="2 2.45" />],
  };
  const [color, mark] = marks[label];
  return <svg viewBox="0 0 12 12" width="10" height="10" aria-hidden className={cx("shrink-0", color)}>{mark}</svg>;
}

export const LABEL_NAMES: Record<Label, string> = {
  dofollow: "Dofollow", mixed: "Mixed", nofollow: "Nofollow", unknown: "Unknown",
};

export function LabelBadge({ label, byHand }: { label: Label | null; byHand?: boolean }) {
  if (!label) return <span className="text-text-3">Not yet</span>;
  return (
    <span className="inline-flex min-w-0 items-center gap-1.5 text-text">
      <LabelMark label={label} />
      {LABEL_NAMES[label]}
      {byHand && <span className="truncate text-meta text-text-3">by hand</span>}
    </span>
  );
}

type Look = [name: string, color: string, icon: ReactNode];
const size = { size: 13, "aria-hidden": true } as const;

const SITE: Record<string, Look> = {
  new: ["Queued", "text-text-3", <Clock {...size} />],
  crawled: ["Stored", "text-good", <Check {...size} />],
  skipped: ["Skipped", "text-text-3", <CircleSlash {...size} />],
  blocked: ["Blocked", "text-text-3", <Ban {...size} />],
  failed: ["Failed", "text-bad", <X {...size} />],
  stopped: ["Stopped", "text-text-3", <Square {...size} />],
};
const RUN: Record<RunState, Look> = {
  queued: ["Queued", "text-text-3", <Clock {...size} />],
  running: ["Running", "text-good", <Loader {...size} className="animate-[spin_2.4s_linear_infinite]" />],
  pausing: ["Pausing…", "text-warn", <Pause {...size} />],
  paused: ["Paused", "text-warn", <Pause {...size} />],
  stopping: ["Stopping…", "text-warn", <Square {...size} />],
  stopped: ["Stopped", "text-text-3", <Square {...size} />],
  completed: ["Completed", "text-good", <Check {...size} />],
  failed: ["Failed", "text-bad", <X {...size} />],
};

function Status({ look: [name, color, icon] }: { look: Look }) {
  return (
    <span className="inline-flex items-center gap-1.5 align-middle whitespace-nowrap text-text-2">
      <span className={color}>{icon}</span>
      {name}
    </span>
  );
}
export const siteStatusName = (status: string) => SITE[status]?.[0] ?? status;
export const runStateName = (state: RunState) => RUN[state][0];
export const SiteStatus = ({ status }: { status: string }) => (
  <Status look={SITE[status] ?? [status, "text-text-3", <CircleDashed {...size} />]} />
);
export const RunStatus = ({ state }: { state: RunState }) => <Status look={RUN[state]} />;

export function Notice({ level, children, action }: { level: "warning" | "error" | "good"; children: ReactNode; action?: ReactNode }) {
  const [color, word] = { warning: ["text-warn", "Warning"], error: ["text-bad", "Problem"], good: ["text-good", "Fine"] }[level] as [string, string];
  return (
    <div className="flex min-h-9 items-start gap-2 py-2">
      <span className={cx("mt-[3px]", color)}>
        {level === "good" ? <Check size={14} aria-hidden /> : <TriangleAlert size={14} aria-hidden />}
      </span>
      <span className="sr-only">{word}: </span>
      <div className="wrap-any min-w-0 flex-1 text-text-2">{children}</div>
      {action}
    </div>
  );
}
