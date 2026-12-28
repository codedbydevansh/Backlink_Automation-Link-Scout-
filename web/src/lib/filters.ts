import type { Facets, FilterIn, Label } from "../api/client";
import { LABEL_NAMES, siteStatusName } from "../ui/status";

/** The Sites filter lives in the address, with the same names as in the API. */

export const NONE = "none";
/** Limits on numbers: address and API use the same names. */
export const LIMITS = { min_traffic: 10 ** 12, min_rank: 100, max_spam: 100 } as const;
export type LimitKey = keyof typeof LIMITS;
const LIMIT_KEYS = Object.keys(LIMITS) as LimitKey[];
export function readLimit(key: LimitKey, text: string | null): number | null {
  const n = text && /^\d+$/.test(text.trim()) ? Number(text) : null;
  return n !== null && n <= LIMITS[key] ? n : null;
}
const LISTS = ["category", "language", "niche", "label", "status", "pricing", "has"] as const;
export type ListKey = (typeof LISTS)[number];

export const PRICING: Record<string, string> = {
  free: "Free", paid: "Paid", sponsored: "Sponsored", not_stated: "Not stated",
};
export const HAS: Record<string, string> = { email: "Email", form: "Contact form", guidelines: "Guidelines page" };
export const STAGES: Record<string, string> = {
  discovered: "Discovered", queued: "Queued", crawling: "Crawling", classified: "Classified",
  stored: "Stored", skipped: "Skipped", failed: "Failed",
};
export const FILTER_NAMES: Record<string, string> = {
  min_traffic: "Monthly traffic", min_rank: "Link rank", max_spam: "Spam score",
  category: "Category", language: "Language", shortlisted: "Shortlist",
  niche: "Niche", label: "Label", status: "Status", pricing: "Pricing", has: "Has",
  min_confidence: "Confidence", stage: "Stage", review: "Review", run_id: "Run", excluded: "Excluded",
};

const languages = new Intl.DisplayNames(["en"], { type: "language", fallback: "code" });
function languageName(code: string): string {
  try {
    return languages.of(code) ?? code;
  } catch {
    return code; // whatever the site wrote there
  }
}

export function valueName(key: string, value: string): string {
  if (value === NONE) return { niche: "No niche", category: "Not known", language: "Not known", label: "Not yet", pricing: "No guidelines page" }[key] ?? "None";
  if (key === "label") return LABEL_NAMES[value as Label] ?? value;
  if (key === "status") return siteStatusName(value);
  if (key === "pricing") return PRICING[value] ?? value;
  if (key === "has") return HAS[value] ?? value;
  if (key === "stage") return STAGES[value] ?? value;
  if (key === "language") return languageName(value);
  return value;
}

export function readFilter(params: URLSearchParams): FilterIn {
  const confidence = Number(params.get("min_confidence"));
  return {
    q: params.get("q") ?? "",
    category: params.getAll("category"),
    language: params.getAll("language"),
    niche: params.getAll("niche"),
    label: params.getAll("label"),
    status: params.getAll("status"),
    pricing: params.getAll("pricing"),
    has: params.getAll("has").filter((v): v is "email" => v in HAS),
    min_confidence: confidence > 0 && confidence <= 1 ? confidence : null,
    stage: params.get("stage"),
    review: params.get("review") === "true",
    run_id: params.get("run_id"),
    excluded: params.get("excluded") === "true",
    shortlisted: params.get("shortlisted") === "true",
    min_traffic: readLimit("min_traffic", params.get("min_traffic")),
    min_rank: readLimit("min_rank", params.get("min_rank")),
    max_spam: readLimit("max_spam", params.get("max_spam")),
  };
}

/** Only what is set, for the address, a saved view or the API. */
export function filterQuery(f: FilterIn): Record<string, string | string[]> {
  const out: Record<string, string | string[]> = {};
  if (f.q) out.q = f.q;
  for (const key of LISTS) if (f[key]?.length) out[key] = f[key] as string[];
  if (f.min_confidence) out.min_confidence = String(f.min_confidence);
  if (f.stage) out.stage = f.stage;
  if (f.review) out.review = "true";
  if (f.run_id) out.run_id = f.run_id;
  if (f.excluded) out.excluded = "true";
  if (f.shortlisted) out.shortlisted = "true";
  for (const key of LIMIT_KEYS) if (f[key] !== null && f[key] !== undefined) out[key] = String(f[key]);
  return out;
}

export interface ChipInfo { key: string; name: string; value: string }
export function chips(f: FilterIn): ChipInfo[] {
  return Object.entries(filterQuery(f))
    .filter(([key]) => key !== "q")
    .map(([key, value]) => ({
      key,
      name: FILTER_NAMES[key] ?? key,
      value:
        key === "min_confidence" ? `at least ${Math.round(Number(value) * 100)}%`
        : key === "min_traffic" || key === "min_rank" ? `at least ${Number(value).toLocaleString("en-US")}`
        : key === "max_spam" ? `at most ${Number(value)}%`
        : key === "review" ? "needs a decision"
        : key === "excluded" ? "only excluded sites"
        : key === "shortlisted" ? "only these"
        : (Array.isArray(value) ? value : [value]).map((v) => valueName(key, v)).join(", "),
    }));
}

export const BUILT_IN_VIEWS = [
  { name: "Dofollow, free, has email", query: "label=dofollow&pricing=free&has=email" },
  { name: "Dofollow with a contact email", query: "label=dofollow&has=email" },
  { name: "Needs a decision", query: "review=true" },
  { name: "Failed", query: "status=failed" },
  { name: "Excluded", query: "excluded=true" },
];

export const facetValues = (facets: Facets | undefined, key: Exclude<ListKey, "has">) =>
  Object.entries(facets?.[key] ?? {}).sort((a, b) => b[1] - a[1]);
