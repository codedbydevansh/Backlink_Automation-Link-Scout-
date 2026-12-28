import createClient, { type Middleware } from "openapi-fetch";
import type { components, paths } from "./schema";

type S = components["schemas"];
export type Label = S["SiteRow"]["label"] & string;
export type RunState = S["RunOut"]["status"];
export type SiteRow = S["SiteRow"];
export type MarketSite = S["MarketSite"];
export type SiteDetail = S["SiteDetail"];
export type Policy = S["Policy"];
export type Run = S["RunOut"];
export type RunDetail = S["RunDetail"];
export type LogLine = S["LogLine"];
export type Overview = S["Overview"];
export type Attention = S["Attention"];
export type Facets = S["Facets"];
export type SettingsOut = S["SettingsOut"];
export type SeedPreview = S["SeedPreview"];
export type Numbers = S["NumbersStatus"];
export type Estimate = S["Estimate"];
export type FilterIn = S["FilterIn"];
export type Selection = S["Selection"];
export type BulkIn = S["BulkIn"];
export type View = S["ViewOut"];

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}

function messageOf(body: unknown, status: number): string {
  const detail = (body as { detail?: unknown } | undefined)?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) return "Some of the values are not valid.";
  return status >= 500 ? "The server had a problem. Try again." : `The server refused this (${status}).`;
}

const onError: Middleware = {
  async onResponse({ response }) {
    if (response.ok) return undefined;
    const body: unknown = await response.clone().json().catch(() => undefined);
    throw new ApiError(messageOf(body, response.status), response.status);
  },
  onError() {
    return new ApiError("The dashboard is not reachable. Is it still running?", 0);
  },
};

export const http = createClient<paths>({
  // proves that the request comes from this page; see dashboard/security.py
  headers: { "x-waypost": "1" },
  querySerializer: { array: { style: "form", explode: true } },
});
http.use(onError);

/** Errors are thrown by the middleware, so there is always data here. */
export async function ok<T>(call: Promise<{ data?: T }>): Promise<T> {
  return (await call).data as T;
}
