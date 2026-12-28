const whole = new Intl.NumberFormat("en-US");
const dateTime = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
const clock = new Intl.DateTimeFormat(undefined, { timeStyle: "medium" });
const day = new Intl.DateTimeFormat(undefined, { day: "numeric", month: "short", year: "numeric" });

export const num = (n: number) => whole.format(n);
const compact = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 });
/** 577,820 as 577.8K; the full number belongs in a title or a tip next to it. */
export const short = (n: number) => compact.format(n);

/** Whole years since a day such as 2009-03-04. */
export function yearsSince(day: string, now = new Date()): number {
  const from = new Date(`${day}T00:00:00Z`);
  const birthday = Date.UTC(now.getUTCFullYear(), from.getUTCMonth(), from.getUTCDate());
  return Math.max(0, now.getUTCFullYear() - from.getUTCFullYear() - (birthday > now.getTime() ? 1 : 0));
}

export const count = (n: number, one: string, many = `${one}s`) =>
  `${num(n)} ${n === 1 ? one : many}`;
export const fullDate = (iso: string) => dateTime.format(new Date(iso));
export const clockTime = (iso: string | number) => clock.format(new Date(iso));
export const shortDate = (iso: string) => day.format(new Date(iso));
export const money = (n: number) => `$${n.toFixed(n < 1 ? 3 : 2)}`;

export function ago(iso: string | null | undefined): string {
  if (!iso) return "Never";
  const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (s < 60) return "Just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  const days = Math.floor(s / 86400);
  return days < 30 ? `${days} ${days === 1 ? "day" : "days"} ago` : shortDate(iso);
}

export function duration(seconds: number): string {
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const s = Math.floor(seconds % 60);
  if (h) return `${h} h ${String(m).padStart(2, "0")} min`;
  if (m >= 10) return `${m} min`;
  return m ? `${m} min ${String(s).padStart(2, "0")} s` : `${s} s`;
}

/** Only web links are ever opened; anything else is shown as text. */
export function webLink(url: string | null | undefined): string | null {
  if (!url) return null;
  try {
    const { protocol } = new URL(url);
    return protocol === "https:" || protocol === "http:" ? url : null;
  } catch {
    return null;
  }
}
export const withoutScheme = (url: string) => url.replace(/^https?:\/\/(www\.)?/, "");
