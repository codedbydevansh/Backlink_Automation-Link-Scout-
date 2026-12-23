import { RotateCw } from "lucide-react";
import type { ReactNode } from "react";
import { cx } from "../lib/cx";
import { Button } from "./basics";

export const Skeleton = ({ className }: { className?: string }) => <div aria-hidden className={cx("skeleton h-3", className)} />;

export function Empty({ title, children, action }: { title: string; children?: ReactNode; action?: ReactNode }) {
  return (
    <div className="flex flex-col items-center justify-center gap-1 px-6 py-16 text-center">
      <p className="font-medium text-text">{title}</p>
      {children && <p className="max-w-96 text-text-3">{children}</p>}
      {action && <div className="mt-3 flex gap-2">{action}</div>}
    </div>
  );
}

export function Failure({ error, onRetry, what }: { error: unknown; onRetry: () => void; what: string }) {
  return (
    <div role="alert" className="flex flex-col items-center justify-center gap-1 px-6 py-16 text-center">
      <p className="font-medium text-text">{what} could not be loaded</p>
      <p className="wrap-any max-w-96 text-text-3">{error instanceof Error ? error.message : "Unknown problem."}</p>
      <Button className="mt-3" icon={<RotateCw size={13} />} onClick={onRetry}>Try again</Button>
    </div>
  );
}
