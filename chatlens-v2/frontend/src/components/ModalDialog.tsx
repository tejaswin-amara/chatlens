"use client";

import { useEffect, useId, useRef, type ReactNode } from "react";
import { X } from "lucide-react";
import clsx from "clsx";

interface ModalDialogProps {
  open: boolean;
  onClose: () => void;
  title: string;
  subtitle?: string;
  icon?: ReactNode;
  headerActions?: ReactNode;
  footer?: ReactNode;
  maxWidthClass?: string;
  headerClassName?: string;
  panelClassName?: string;
  bodyClassName?: string;
  children: ReactNode;
}

export default function ModalDialog({
  open,
  onClose,
  title,
  subtitle,
  icon,
  headerActions,
  footer,
  maxWidthClass = "max-w-2xl",
  headerClassName,
  panelClassName,
  bodyClassName,
  children,
}: ModalDialogProps) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const titleId = useId();

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!open || !dialog) return;

    dialog.setAttribute("closedby", "any");
    if (!dialog.open) {
      if (typeof dialog.showModal === "function") {
        dialog.showModal();
      } else {
        dialog.setAttribute("open", "");
      }
    }

    const handleNativeClose = () => {
      dialog.returnValue = "";
      onClose();
    };
    dialog.addEventListener("close", handleNativeClose);

    // Fallback for browsers without <dialog closedby="any"> (e.g. Safari)
    let cleanupOutside: (() => void) | undefined;
    if (!("closedBy" in HTMLDialogElement.prototype)) {
      const isOutside = (e: PointerEvent) => {
        const r = dialog.getBoundingClientRect();
        return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
      };
      let pressedOutside = false;
      const onPointerDown = (e: PointerEvent) => {
        pressedOutside = isOutside(e);
      };
      const onPointerUp = (e: PointerEvent) => {
        if (pressedOutside && isOutside(e)) {
          if (typeof dialog.close === "function") {
            dialog.close();
          } else {
            onClose();
          }
        }
        pressedOutside = false;
      };
      dialog.addEventListener("pointerdown", onPointerDown);
      dialog.addEventListener("pointerup", onPointerUp);
      cleanupOutside = () => {
        dialog.removeEventListener("pointerdown", onPointerDown);
        dialog.removeEventListener("pointerup", onPointerUp);
      };
    }

    return () => {
      dialog.removeEventListener("close", handleNativeClose);
      cleanupOutside?.();
      if (dialog.open && typeof dialog.close === "function") {
        dialog.close();
      }
    };
  }, [open, onClose]);

  if (!open) return null;

  return (
    <dialog
      ref={dialogRef}
      aria-labelledby={titleId}
      className={clsx(
        "m-auto w-[calc(100%-2rem)] rounded-brand border border-brand-border bg-brand-bg p-0 text-brand-text shadow-2xl backdrop:bg-black/70 backdrop:backdrop-blur-sm animate-fade-in",
        maxWidthClass,
        panelClassName
      )}
    >
      <div className="flex max-h-[85dvh] flex-col overflow-hidden">
        <div
          className={clsx(
            "flex items-center justify-between border-b border-brand-border bg-brand-card/50 p-4 px-6",
            headerClassName
          )}
        >
          <div className="flex items-center gap-2.5 min-w-0">
            {icon}
            <div className="min-w-0">
              <h1 id={titleId} className="text-base font-semibold text-brand-text-bright truncate">
                {title}
              </h1>
              {subtitle && <p className="text-xs text-brand-text-dim">{subtitle}</p>}
            </div>
          </div>
          <div className="flex items-center gap-2 shrink-0">
            {headerActions}
            <button
              type="button"
              onClick={onClose}
              aria-label="Close dialog"
              className="p-1.5 rounded-brand-sm border border-brand-border hover:bg-white/5 text-brand-text-dim hover:text-brand-text transition-colors spring-click"
            >
              <X size={16} />
            </button>
          </div>
        </div>

        <div className={clsx("flex-1 overflow-y-auto", bodyClassName)}>{children}</div>

        {footer}
      </div>
    </dialog>
  );
}
