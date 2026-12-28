import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type BulkIn, http, ok, type Overview, type Run, type Selection } from "../api/client";
import { toast } from "../ui/toasts";
import { count } from "./format";

export const useSession = () =>
  useQuery({ queryKey: ["session"], queryFn: () => ok(http.GET("/api/session")), staleTime: Infinity });

export function useLogout() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () => ok(http.POST("/api/logout")),
    onSuccess: (session) => {
      client.setQueryData(["session"], session); // shows the login page
      client.removeQueries({ predicate: (q) => q.queryKey[0] !== "session" }); // nothing stays in memory
    },
    onError: toast.failed,
  });
}

/** Kept fresh by the live connection. */
export const useOverview = () =>
  useQuery<Overview>({ queryKey: ["overview"], queryFn: () => ok(http.GET("/api/overview")), staleTime: 30_000 });

export const useFacets = () =>
  useQuery({ queryKey: ["facets"], queryFn: () => ok(http.GET("/api/sites/facets")), staleTime: 10_000 });

export const useMarketFacets = () =>
  useQuery({ queryKey: ["facets", "market"], queryFn: () => ok(http.GET("/api/market/facets")), staleTime: 10_000 });

export const useCategories = () =>
  useQuery({ queryKey: ["categories"], queryFn: () => ok(http.GET("/api/market/categories")), staleTime: Infinity });

export const useSite = (id: number) =>
  useQuery({
    queryKey: ["site", id],
    queryFn: () => ok(http.GET("/api/sites/{site_id}", { params: { path: { site_id: id } } })),
    placeholderData: keepPreviousData,
  });

export const useSettings = () =>
  useQuery({ queryKey: ["settings"], queryFn: () => ok(http.GET("/api/settings")), staleTime: 10_000 });

export const useViews = () =>
  useQuery({ queryKey: ["views"], queryFn: () => ok(http.GET("/api/views")), staleTime: 60_000 });

/** After a change of ours: everything on screen may be different. */
export function useRefresh() {
  const client = useQueryClient();
  return (except: string[] = ["session"]) =>
    client.invalidateQueries({ predicate: (q) => !except.includes(String(q.queryKey[0])) });
}

const DONE = { pause: "Run paused", resume: "Run resumed", stop: "Run stopped", retry: "Retry started" };
type Action = keyof typeof DONE;

export function useRunAction(onDone?: (run: Run) => void) {
  const refresh = useRefresh();
  return useMutation({
    mutationFn: ({ id, action }: { id: string; action: Action }) =>
      ok(http.POST(`/api/runs/{run_id}/${action}` as "/api/runs/{run_id}/pause", { params: { path: { run_id: id } } })),
    onSuccess: (run, { action }) => {
      // still "Pausing…" or "Stopping…"? The run itself shows that until the workers confirm.
      if (!run.status.endsWith("ing") || action === "resume") toast.done(DONE[action]);
      onDone?.(run);
    },
    onError: toast.failed,
    onSettled: () => refresh(),
  });
}

const BULK: Record<BulkIn["action"], string> = {
  recrawl: "Re-crawling", set_niche: "Niche changed for", set_category: "Category changed for",
  exclude: "Excluded", include: "Included again:",
  shortlist: "Added to the shortlist:", unshortlist: "Taken off the shortlist:",
};

export function useBulk() {
  const refresh = useRefresh();
  const bulk = useMutation({
    mutationFn: (body: BulkIn) => ok(http.POST("/api/sites/bulk", { body })),
    onSuccess: (result, body) => {
      const undo =
        body.action === "exclude" && body.selection.ids
          ? { label: "Undo", run: () => bulk.mutate({ ...body, action: "include" }) }
          : undefined;
      toast.done(`${BULK[body.action]} ${count(result.changed, "site")}`, undo);
    },
    onError: toast.failed,
    onSettled: () => refresh(),
  });
  return bulk;
}

export function useExport() {
  return useMutation({
    mutationFn: async (selection: Selection) => {
      const blob = await ok(http.POST("/api/sites/export", { body: selection, parseAs: "blob" }));
      const link = document.createElement("a");
      link.href = URL.createObjectURL(blob as unknown as Blob);
      link.download = `sites-${new Date().toISOString().slice(0, 10)}.csv`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 10_000);
    },
    onSuccess: () => toast.done("CSV exported"),
    onError: toast.failed,
  });
}
