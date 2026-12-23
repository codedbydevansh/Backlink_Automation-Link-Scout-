import * as RCheckbox from "@radix-ui/react-checkbox";
import * as RDialog from "@radix-ui/react-dialog";
import * as RMenu from "@radix-ui/react-dropdown-menu";
import * as RSwitch from "@radix-ui/react-switch";
import * as RTooltip from "@radix-ui/react-tooltip";
import { Check, ChevronRight, Minus, X } from "lucide-react";
import type { ReactNode } from "react";
import { cx } from "../lib/cx";
import { IconButton, Kbd } from "./basics";

/* ------------------------------------------------------------------------ tooltip */

export const TipProvider = ({ children }: { children: ReactNode }) => (
  <RTooltip.Provider delayDuration={400} skipDelayDuration={200}>{children}</RTooltip.Provider>
);

export function Tip({ text, children }: { text: ReactNode; children: ReactNode }) {
  return (
    <RTooltip.Root>
      <RTooltip.Trigger asChild>{children}</RTooltip.Trigger>
      <RTooltip.Portal>
        <RTooltip.Content
          sideOffset={6}
          collisionPadding={8}
          className="fade-in z-60 max-w-72 rounded-control border border-line-strong bg-popover px-2 py-1 text-meta text-text-2 shadow-pop"
        >
          {text}
        </RTooltip.Content>
      </RTooltip.Portal>
    </RTooltip.Root>
  );
}

/* ----------------------------------------------------------------- checkbox, switch */

export function Checkbox({
  checked, onChange, label, showLabel, tabIndex, id,
}: {
  checked: boolean | "indeterminate";
  onChange: (on: boolean) => void;
  label: string;
  showLabel?: boolean;
  tabIndex?: number;
  id?: string;
}) {
  const box = (
    <RCheckbox.Root
      id={id}
      checked={checked}
      tabIndex={tabIndex}
      onCheckedChange={(v) => onChange(v === true)}
      aria-label={showLabel ? undefined : label}
      className="press flex size-4 shrink-0 items-center justify-center rounded-[4px] border border-text-3 bg-transparent text-on-accent hover:border-text data-[state=checked]:border-accent data-[state=checked]:bg-accent data-[state=indeterminate]:border-accent data-[state=indeterminate]:bg-accent"
    >
      <RCheckbox.Indicator>
        {checked === "indeterminate" ? <Minus size={12} strokeWidth={3} /> : <Check size={12} strokeWidth={3} />}
      </RCheckbox.Indicator>
    </RCheckbox.Root>
  );
  if (!showLabel) return box;
  return (
    <label className="flex min-h-7 items-center gap-2 text-text-2">
      {box}
      <span className="wrap-any min-w-0">{label}</span>
    </label>
  );
}

export function Switch({ checked, onChange, id }: { checked: boolean; onChange: (on: boolean) => void; id: string }) {
  return (
    <RSwitch.Root
      id={id}
      checked={checked}
      onCheckedChange={onChange}
      className="press relative h-4 w-7 shrink-0 rounded-full border border-text-3 bg-transparent data-[state=checked]:border-accent data-[state=checked]:bg-accent"
    >
      <RSwitch.Thumb className="block size-2.5 translate-x-0.5 rounded-full bg-text-3 transition-transform duration-120 data-[state=checked]:translate-x-3.5 data-[state=checked]:bg-on-accent" />
    </RSwitch.Root>
  );
}

/* ------------------------------------------------------------------------- dialogs */

export function Dialog({
  open, onClose, title, description, children, footer, width = 440,
}: {
  open: boolean;
  onClose: () => void;
  title: string;
  description?: ReactNode;
  children?: ReactNode;
  footer?: ReactNode;
  width?: number;
}) {
  return (
    <RDialog.Root open={open} onOpenChange={(o) => !o && onClose()}>
      <RDialog.Portal>
        <RDialog.Overlay className="fade-in fixed inset-0 z-40 bg-scrim" />
        <RDialog.Content
          aria-describedby={description ? undefined : ""}
          style={{ width: `min(${width}px, calc(100vw - 24px))` }}
          className="fixed top-[14vh] left-1/2 z-50 flex max-h-[76vh] -translate-x-1/2 flex-col rounded-dialog border border-line-strong bg-popover shadow-pop"
        >
          <div className="flex items-start justify-between gap-4 px-5 pt-4">
            <div className="min-w-0">
              <RDialog.Title className="text-[15px] leading-6 font-semibold text-text">{title}</RDialog.Title>
              {description && (
                <RDialog.Description className="mt-1 text-text-2">{description}</RDialog.Description>
              )}
            </div>
            <RDialog.Close asChild>
              <IconButton label="Close" tip={false} className="-mr-2"><X size={15} /></IconButton>
            </RDialog.Close>
          </div>
          {children && <div className="min-h-0 overflow-y-auto px-5 py-4">{children}</div>}
          {footer && (
            <div className={cx("flex items-center justify-end gap-2 px-5 pb-4", !children && "pt-5")}>{footer}</div>
          )}
        </RDialog.Content>
      </RDialog.Portal>
    </RDialog.Root>
  );
}

/* --------------------------------------------------------------------------- menus */

const popClass =
  "pop-in z-50 max-h-[min(420px,var(--radix-dropdown-menu-content-available-height))] min-w-48 max-w-80 overflow-y-auto rounded-panel border border-line-strong bg-popover p-1 shadow-pop";
const itemClass =
  "flex min-h-7 select-none items-center gap-2 rounded-[4px] px-2 text-text-2 outline-none data-[highlighted]:bg-selection data-[highlighted]:text-text data-[disabled]:text-off data-[state=open]:bg-selection";

export function Menu({
  trigger, children, align = "start",
}: { trigger: ReactNode; children: ReactNode; align?: "start" | "end" }) {
  return (
    <RMenu.Root modal={false}>
      <RMenu.Trigger asChild>{trigger}</RMenu.Trigger>
      <RMenu.Portal>
        <RMenu.Content sideOffset={4} collisionPadding={8} align={align} className={popClass}>
          {children}
        </RMenu.Content>
      </RMenu.Portal>
    </RMenu.Root>
  );
}

export function MenuItem({
  icon, children, onSelect, disabled, shortcut, danger,
}: {
  icon?: ReactNode;
  children: ReactNode;
  onSelect: () => void;
  disabled?: boolean;
  shortcut?: string;
  danger?: boolean;
}) {
  return (
    <RMenu.Item disabled={disabled} onSelect={onSelect} className={cx(itemClass, danger && "text-bad")}>
      {icon && <span className="text-text-3">{icon}</span>}
      <span className="min-w-0 flex-1 truncate">{children}</span>
      {shortcut && <Kbd>{shortcut}</Kbd>}
    </RMenu.Item>
  );
}

/** Stays open, so several values can be chosen. */
export function MenuCheck({
  checked, onChange, children, count,
}: { checked: boolean; onChange: (on: boolean) => void; children: ReactNode; count?: string }) {
  return (
    <RMenu.CheckboxItem
      checked={checked}
      onCheckedChange={onChange}
      onSelect={(e) => e.preventDefault()}
      className={itemClass}
    >
      <span className="flex size-4 shrink-0 items-center justify-center text-accent-text">
        <RMenu.ItemIndicator><Check size={13} /></RMenu.ItemIndicator>
      </span>
      <span className="min-w-0 flex-1 truncate">{children}</span>
      {count && <span className="pl-3 text-meta text-text-3">{count}</span>}
    </RMenu.CheckboxItem>
  );
}

export function SubMenu({ label, icon, children }: { label: string; icon?: ReactNode; children: ReactNode }) {
  return (
    <RMenu.Sub>
      <RMenu.SubTrigger className={itemClass}>
        {icon && <span className="text-text-3">{icon}</span>}
        <span className="flex-1">{label}</span>
        <ChevronRight size={13} className="text-text-3" />
      </RMenu.SubTrigger>
      <RMenu.Portal>
        <RMenu.SubContent sideOffset={2} collisionPadding={8} className={popClass}>{children}</RMenu.SubContent>
      </RMenu.Portal>
    </RMenu.Sub>
  );
}

export const MenuLine = () => <RMenu.Separator className="my-1 h-px bg-line" />;
export const MenuTitle = ({ children }: { children: ReactNode }) => (
  <RMenu.Label className="px-2 py-1 text-meta text-text-3">{children}</RMenu.Label>
);
