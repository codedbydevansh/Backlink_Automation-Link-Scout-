import { Check, Copy, ExternalLink as ExternalIcon, X } from "lucide-react";
import {
  type ButtonHTMLAttributes,
  type InputHTMLAttributes,
  type ReactNode,
  type Ref,
  useState,
} from "react";
import { cx } from "../lib/cx";
import { webLink, withoutScheme } from "../lib/format";
import { Tip } from "./overlays";

/* ------------------------------------------------------------------------ buttons */

const KINDS = {
  // one per screen
  primary: "bg-accent text-on-accent hover:bg-accent-hover",
  plain: "bg-hover border border-line text-text-2 hover:bg-selected hover:text-text",
  quiet: "text-text-3 hover:bg-hover hover:text-text",
  danger: "bg-hover border border-line text-bad hover:bg-selected",
} as const;

export interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  kind?: keyof typeof KINDS;
  icon?: ReactNode;
  /** Waiting for the server: shown, and cannot be pressed again. */
  busy?: boolean;
  shortcut?: string;
  ref?: Ref<HTMLButtonElement>;
}

export function Button({
  kind = "plain", icon, busy, shortcut, className, children, disabled, ...rest
}: ButtonProps) {
  return (
    <button
      type="button"
      disabled={disabled || busy}
      aria-busy={busy || undefined}
      className={cx(
        "press inline-flex h-7 shrink-0 items-center justify-center gap-1.5 whitespace-nowrap rounded-control px-2.5 font-medium",
        "disabled:border-line disabled:bg-transparent disabled:text-text-3 disabled:border",
        KINDS[kind],
        className,
      )}
      {...rest}
    >
      {icon}
      {children}
      {shortcut && <Kbd>{shortcut}</Kbd>}
    </button>
  );
}

export function IconButton({
  label, children, className, tip = true, ...rest
}: ButtonHTMLAttributes<HTMLButtonElement> & { label: string; tip?: boolean; ref?: Ref<HTMLButtonElement> }) {
  const button = (
    <button
      type="button"
      aria-label={label}
      className={cx(
        "press inline-flex size-7 shrink-0 items-center justify-center rounded-control text-text-3 hover:bg-hover hover:text-text disabled:text-off",
        className,
      )}
      {...rest}
    >
      {children}
    </button>
  );
  return tip ? <Tip text={label}>{button}</Tip> : button;
}

export const Kbd = ({ children }: { children: ReactNode }) => (
  <kbd className="inline-flex h-4 min-w-4 items-center justify-center rounded-[4px] border border-line-strong px-1 font-sans text-[11px] leading-none text-text-3">
    {children}
  </kbd>
);

/* ------------------------------------------------------------------------- fields */

export const fieldClass =
  "press h-8 rounded-control border border-line-strong bg-field px-2.5 text-text hover:border-text-off focus-visible:outline-offset-0 disabled:text-off";

export function Input({ className, ...rest }: InputHTMLAttributes<HTMLInputElement> & { ref?: Ref<HTMLInputElement> }) {
  const width = /(^| )w-/.test(className ?? "") ? "" : "w-full";
  return <input className={cx(fieldClass, width, className)} autoComplete="off" spellCheck={false} {...rest} />;
}

export function Field({
  label, hint, error, htmlFor, children,
}: { label: string; hint?: ReactNode; error?: string | null; htmlFor: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-1.5">
      <label htmlFor={htmlFor} className="font-medium text-text">
        {label}
      </label>
      {children}
      {error ? (
        <p role="alert" className="text-meta text-bad">{error}</p>
      ) : (
        hint && <p className="text-meta text-text-3">{hint}</p>
      )}
    </div>
  );
}

/** A filter that is on. The cross removes it. */
export function Chip({ name, value, onRemove }: { name: string; value: string; onRemove: () => void }) {
  return (
    <span className="inline-flex h-6 max-w-72 items-center rounded-control border border-line bg-hover pl-2 text-meta">
      <span className="text-text-3">{name}</span>
      <span className="ml-1 truncate text-text">{value}</span>
      <button
        type="button"
        aria-label={`Remove filter ${name}: ${value}`}
        onClick={onRemove}
        className="press ml-1 flex h-full w-6 shrink-0 items-center justify-center rounded-r-control text-text-3 hover:bg-selected hover:text-text"
      >
        <X size={12} />
      </button>
    </span>
  );
}

/* -------------------------------------------------------------------------- links */

/** A link to a crawled site. Not http(s)? Then it is only text. */
export function ExternalLink({ url, children, className }: { url: string; children?: ReactNode; className?: string }) {
  const href = webLink(url);
  const text = children ?? withoutScheme(url);
  if (!href) return <span className={cx("wrap-any", className)}>{text}</span>;
  return (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      className={cx("press wrap-any text-accent-text hover:underline", className)}
    >
      {text}
      <ExternalIcon size={11} aria-hidden className="ml-1 inline-block align-[-1px] opacity-70" />
      <span className="sr-only"> (opens in a new tab)</span>
    </a>
  );
}

export function CopyButton({ value, what }: { value: string; what: string }) {
  const [done, setDone] = useState(false);
  return (
    <IconButton
      label={done ? "Copied" : `Copy ${what}`}
      className="size-6"
      onClick={async () => {
        await navigator.clipboard.writeText(value);
        setDone(true);
        setTimeout(() => setDone(false), 1500);
      }}
    >
      {done ? <Check size={13} /> : <Copy size={13} />}
    </IconButton>
  );
}

/* ------------------------------------------------------------------------- layout */

export function Section({
  title, aside, children, className,
}: { title: string; aside?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={className} aria-label={title}>
      <div className="mb-2 flex min-h-7 items-center justify-between gap-3">
        <h2 className="font-medium text-text">{title}</h2>
        {aside}
      </div>
      {children}
    </section>
  );
}

/** A thin bar that shows a share of the whole; the number always stands next to it. */
export function Bar({ share, label }: { share: number; label?: string }) {
  const width = `${Math.min(100, Math.max(0, share * 100))}%`;
  const meter = label
    ? { role: "progressbar", "aria-label": label, "aria-valuenow": Math.round(share * 100), "aria-valuemin": 0, "aria-valuemax": 100 }
    : { "aria-hidden": true };
  return (
    <div {...meter} className="h-[3px] w-full overflow-hidden rounded-full bg-line">
      <div className={cx("h-full rounded-full bg-text-3", !label && "ml-auto")} style={{ width }} />
    </div>
  );
}
