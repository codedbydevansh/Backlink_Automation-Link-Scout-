import { Check, TriangleAlert, X } from "lucide-react";
import { useSyncExternalStore } from "react";
import { Button, IconButton } from "./basics";

interface Toast {
  id: number;
  text: string;
  bad?: boolean;
  action?: { label: string; run: () => void };
}
let toasts: Toast[] = [];
let next = 1;
const watchers = new Set<() => void>();
const set = (list: Toast[]) => {
  toasts = list;
  watchers.forEach((w) => w());
};
const drop = (id: number) => set(toasts.filter((t) => t.id !== id));

function show(toast: Omit<Toast, "id">) {
  const id = next++;
  set([...toasts.slice(-2), { ...toast, id }]);
  setTimeout(() => drop(id), toast.bad || toast.action ? 8000 : 4000);
}
export const toast = {
  done: (text: string, action?: Toast["action"]) => show({ text, action }),
  failed: (error: unknown) =>
    show({ text: error instanceof Error ? error.message : String(error), bad: true }),
};

export function Toasts() {
  const list = useSyncExternalStore(
    (w) => (watchers.add(w), () => watchers.delete(w)),
    () => toasts,
  );
  return (
    <div role="status" aria-live="polite" className="pointer-events-none fixed right-4 bottom-4 z-60 flex w-80 max-w-[calc(100vw-32px)] flex-col gap-2">
      {list.map((t) => (
        <div key={t.id} className="pop-in pointer-events-auto flex items-start gap-2 rounded-panel border border-line-strong bg-popover py-2 pr-1.5 pl-3 shadow-pop">
          <span className={t.bad ? "mt-1 text-bad" : "mt-1 text-good"}>
            {t.bad ? <TriangleAlert size={14} aria-hidden /> : <Check size={14} aria-hidden />}
          </span>
          <p className="wrap-any min-w-0 flex-1 py-0.5 text-text">{t.text}</p>
          {t.action && (
            <Button kind="quiet" onClick={() => { t.action?.run(); drop(t.id); }}>{t.action.label}</Button>
          )}
          <IconButton label="Dismiss" tip={false} className="size-6" onClick={() => drop(t.id)}><X size={13} /></IconButton>
        </div>
      ))}
    </div>
  );
}
