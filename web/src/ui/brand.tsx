import { useId } from "react";
import { cx } from "../lib/cx";

/** The tool's name: the company's first name, and what it does. To rename the tool, change it
    here and in index.html. */
const COMPANY = "Synapse";
const TOOL = "Link Scout";
export const NAME = `${COMPANY} ${TOOL}`;

/** The company's mark, drawn from the original on synapsetechsolution.com: dots as [x, y, radius]. */
const ARC = [[60.5, 60.4, 3.2], [58, 46, 4.4], [60.5, 31.6, 5], [67.8, 19, 5], [79, 9.6, 4.6], [92.7, 4.6, 4.1], [107.3, 4.6, 3.6], [121, 9.6, 3], [132.2, 19, 2.4], [139.5, 31.6, 1.8]] as const;
const RING = [[12, 30, 1.3], [9, 42, 1.7], [8, 56, 2], [15, 68, 2.4], [28, 73, 2.9], [41, 67, 3.2]] as const;

export function LogoMark({ className }: { className?: string }) {
  const id = useId();
  return (
    <svg viewBox="0 0 150 80" aria-hidden className={className}>
      <defs>
        <linearGradient id={`${id}d`} x1="0" x2="1" y1="1" y2="0"><stop offset="0" stopColor="#7b4fd8" /><stop offset="1" stopColor="#3a74f2" /></linearGradient>
        <radialGradient id={`${id}c`} cx=".38" cy=".32" r=".8"><stop offset="0" stopColor="#2f86ff" /><stop offset="1" stopColor="#0f55e6" /></radialGradient>
      </defs>
      <circle cx="26" cy="50" r="12" fill="#7b4fd8" />
      <circle cx="100" cy="46" r="29" fill={`url(#${id}c)`} />
      <g fill="#6d52dc">{RING.map(([x, y, r]) => <circle key={x} cx={x} cy={y} r={r} />)}</g>
      <g fill={`url(#${id}d)`}>{ARC.map(([x, y, r]) => <circle key={x + y} cx={x} cy={y} r={r} />)}</g>
    </svg>
  );
}

/** The large half of the mark on its own, as the picture of the login page. */
export function Orbit({ className }: { className?: string }) {
  const id = useId();
  return (
    <svg viewBox="50 0 94 78" aria-hidden className={className}>
      <defs>
        <linearGradient id={`${id}d`} x1="0" x2="1" y1="1" y2="0"><stop offset="0" stopColor="#7b4fd8" /><stop offset="1" stopColor="#3a74f2" /></linearGradient>
        <radialGradient id={`${id}c`} cx=".32" cy=".26" r=".85"><stop offset="0" stopColor="#2f86ff" /><stop offset=".55" stopColor="#0f55e6" /><stop offset="1" stopColor="#0a2a78" /></radialGradient>
      </defs>
      <circle cx="100" cy="46" r="29" fill={`url(#${id}c)`} />
      <g fill={`url(#${id}d)`}>{ARC.map(([x, y, r]) => <circle key={x + y} cx={x} cy={y} r={r} />)}</g>
    </svg>
  );
}

/** Mark and name side by side, in the original proportions. `onDark`: on a surface that is dark in both themes. */
export function Logo({ onDark, large, className, textClass }: { onDark?: boolean; large?: boolean; className?: string; textClass?: string }) {
  return (
    <span role="img" aria-label={NAME} className={cx("inline-flex shrink-0 items-center", large ? "gap-3" : "gap-2", className)}>
      <LogoMark className={large ? "h-[34px] w-16" : "h-[24.5px] w-[46px] shrink-0"} />
      <span aria-hidden className={cx("flex flex-col font-brand", textClass)}>
        <span className={cx("font-extrabold tracking-[0.015em] uppercase", large ? "text-[20px] leading-5" : "text-[15px] leading-[15px]", onDark ? "text-white" : "text-text")}>{COMPANY}</span>
        <span className={cx("font-semibold tracking-[0.025em] uppercase", large ? "text-[13px] leading-[15px]" : "text-[10px] leading-[11px]", onDark ? "text-brand-sub-dark" : "text-brand-sub")}>{TOOL}</span>
      </span>
    </span>
  );
}
