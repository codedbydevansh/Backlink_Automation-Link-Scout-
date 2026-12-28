import { useMutation, useQuery } from "@tanstack/react-query";
import { ChartNoAxesColumn } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { http, type Numbers, ok, type Run } from "../api/client";
import { useRefresh } from "../lib/data";
import { count, money } from "../lib/format";
import { Button, Section } from "../ui/basics";
import { Dialog } from "../ui/overlays";
import { Notice } from "../ui/status";
import { toast } from "../ui/toasts";

/** Traffic, backlinks and spam score: how many sites lack them, and is somebody fetching? */
function useNumbers(run?: Run) {
  const refresh = useRefresh();
  const query = useQuery({
    // the state is part of the key: the end of a run changes the answer
    queryKey: ["numbers", run?.run_id ?? "", run?.status ?? ""],
    queryFn: () => ok(http.GET("/api/numbers", { params: { query: { run_id: run?.run_id } } })),
    refetchInterval: ({ state }) => (state.data?.working || state.data?.waiting_usd != null ? 2_000 : false),
  });
  const working = query.data?.working ?? false;
  const before = useRef(false);
  useEffect(() => {
    if (before.current && !working) void refresh(); // the cards have new values
    before.current = working;
  }, [working, refresh]);
  return query.data;
}

function Buy({ data, runId }: { data: Numbers; runId?: string }) {
  const refresh = useRefresh();
  const [asked, setAsked] = useState<Numbers | null>(null); // the price stays as it was shown
  const buy = useMutation({
    mutationFn: (shown: Numbers) => ok(http.POST("/api/numbers", { body: { run_id: runId ?? null, max_cost_usd: shown.cost_usd } })),
    onSuccess: () => toast.done("Getting the numbers"),
    onError: toast.failed,
    onSettled: () => refresh(),
  });
  if (!data.available || (!data.sites && !data.working)) return null;
  const busy = data.working || buy.isPending;
  return (
    <>
      <Button icon={<ChartNoAxesColumn size={13} />} busy={busy} disabled={busy} onClick={() => setAsked(data)}>
        {busy ? "Getting numbers…" : `Get numbers for ${count(data.sites, "site")}`}
      </Button>
      <Dialog
        open={asked !== null} onClose={() => setAsked(null)} title={`Get numbers for ${count(asked?.sites ?? 0, "site")}?`}
        description={`Link rank, linking sites, backlinks, monthly traffic, Google keywords and spam score. This costs ${money(asked?.cost_usd ?? 0)} of your DataForSEO balance, at their list price. It stops by itself if they charge more. The domain age is free.`}
        footer={<>
          <Button onClick={() => setAsked(null)}>Later</Button>
          <Button kind="primary" onClick={() => { if (asked) buy.mutate(asked); setAsked(null); }}>Pay {money(asked?.cost_usd ?? 0)} and get them</Button>
        </>}
      />
    </>
  );
}

/** For the whole marketplace. */
export function NumbersButton() {
  const data = useNumbers();
  return data ? <Buy data={data} /> : null;
}

export function NumbersOfRun({ run }: { run: Run }) {
  const data = useNumbers(run);
  if (!data) return null;
  const spent = data.spent_usd ? ` ${money(data.spent_usd)} spent.` : "";
  const text = data.waiting_usd != null
    ? `They are fetched when this run is completed, for the sites that take guest posts. At most ${money(data.waiting_usd)}.`
    : !run.can_stop && data.available && data.sites
      ? `${count(data.sites, "site")} of this run ${data.sites === 1 ? "takes" : "take"} guest posts and ${data.sites === 1 ? "has" : "have"} no numbers yet.`
      : null;
  if (!text && !data.message) return null;
  return (
    <Section title="Traffic, backlinks and spam score" aside={!run.can_stop && data.waiting_usd == null && <Buy data={data} runId={run.run_id} />}>
      {data.message && (data.failed ? <Notice level="warning">{data.message}{spent}</Notice> : <p className="text-text-2">{data.message}{spent}</p>)}
      {text && <p className="text-text-3">{text}</p>}
    </Section>
  );
}
