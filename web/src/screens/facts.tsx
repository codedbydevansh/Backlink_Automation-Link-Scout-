import type { ReactNode } from "react";
import { cx } from "../lib/cx";
import { count, num, short, yearsSince } from "../lib/format";
import { Tip } from "../ui/overlays";

/** What each number means. The same words stand in the tips and in "About these numbers". */
export const ABOUT = {
  "Link rank": "How strong the links to this site are, from 0 to 100. Higher is better. It comes from DataForSEO and is not the DR of Ahrefs.",
  "Linking sites": "How many different websites link to this site. More useful than the number of backlinks.",
  Backlinks: "All links from other websites. One website can give thousands of them.",
  "Monthly traffic": "Estimated visits from Google in one month, all countries together. An estimate, not a measurement.",
  "Google keywords": "On how many Google result pages the site appears, as far as DataForSEO knows.",
  "Spam score": "Signs of a low-quality site, from 0% to 100%. Lower is better.",
  "Domain age": "Time since the domain was registered, from the public domain records.",
  "Link evidence": "How sure Link Scout is about the link type, from the links in real guest articles.",
} as const;

export function Row({ name, children, missing, exact }: { name: string; children: ReactNode; missing?: boolean; exact?: string }) {
  const about = (ABOUT as Record<string, string>)[name];
  return (
    <div className="flex items-baseline justify-between gap-3">
      <dt className="shrink-0 text-text-3">
        {about ? <Tip text={about}><span className="cursor-help">{name}</span></Tip> : name}
      </dt>
      <dd title={exact} className={cx("wrap-any min-w-0 text-right", missing ? "text-text-3" : "font-medium text-text")}>{children}</dd>
    </div>
  );
}

export function Block({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section aria-label={title} className="min-w-0">
      <h3 className="mb-1 text-meta font-semibold text-text">{title}</h3>
      <dl className="flex flex-col gap-1">{children}</dl>
    </section>
  );
}

/** "Not checked": never asked. "No data": asked, and the source knows nothing. */
export function Amount({ name, value, asked, show = short }: { name: string; value: number | null | undefined; asked: boolean; show?: (n: number) => string }) {
  if (!asked && value == null) return <Row name={name} missing>Not checked</Row>;
  if (value == null) return <Row name={name} missing>No data</Row>;
  return <Row name={name} exact={num(value)}>{show(value)}</Row>;
}

export const age = (day: string) => {
  const years = yearsSince(day);
  return years ? count(years, "year") : "Under 1 year";
};
