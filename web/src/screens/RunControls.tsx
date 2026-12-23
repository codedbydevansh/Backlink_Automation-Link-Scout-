import { Pause, Play, Square } from "lucide-react";
import { useState } from "react";
import type { Run } from "../api/client";
import { useRunAction } from "../lib/data";
import { Button } from "../ui/basics";
import { Dialog } from "../ui/overlays";

/** Pause, Resume and Stop, always in the state the workers have confirmed. */
export function RunControls({ run }: { run: Run }) {
  const action = useRunAction();
  const [asking, setAsking] = useState(false);
  const doing = action.isPending ? action.variables.action : null;
  const go = (name: "pause" | "resume" | "stop") => action.mutate({ id: run.run_id, action: name });
  return (
    <>
      {(run.can_pause || run.status === "pausing") && (
        <Button icon={<Pause size={13} />} busy={doing === "pause" || run.status === "pausing"} onClick={() => go("pause")}>
          {run.status === "pausing" || doing === "pause" ? "Pausing…" : "Pause"}
        </Button>
      )}
      {run.can_resume && (
        <Button icon={<Play size={13} />} busy={doing === "resume"} onClick={() => go("resume")}>{doing === "resume" ? "Resuming…" : "Resume"}</Button>
      )}
      {(run.can_stop || run.status === "stopping") && (
        <Button icon={<Square size={12} />} busy={doing === "stop" || run.status === "stopping"} onClick={() => setAsking(true)}>
          {run.status === "stopping" || doing === "stop" ? "Stopping…" : "Stop"}
        </Button>
      )}
      <Dialog
        open={asking} onClose={() => setAsking(false)} title="Stop this run?"
        description="Workers stop after the page they are on. Finished sites are kept; the others wait for your next run. A stopped run cannot be resumed."
        footer={<>
          <Button onClick={() => setAsking(false)}>Keep running</Button>
          <Button kind="danger" onClick={() => { setAsking(false); go("stop"); }}>Stop run</Button>
        </>}
      />
    </>
  );
}
