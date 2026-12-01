"use client";

import * as DialogPrimitive from "@radix-ui/react-dialog";
import { X } from "lucide-react";
import * as React from "react";

import { cn } from "@/lib/utils";

export const Dialog = DialogPrimitive.Root;
export const DialogTrigger = DialogPrimitive.Trigger;
export const DialogClose = DialogPrimitive.Close;

export function DialogContent({
  title,
  description,
  children,
  className,
  side,
}: {
  title: string;
  description?: string;
  children: React.ReactNode;
  className?: string;
  side?: "left";
}) {
  return (
    <DialogPrimitive.Portal>
      <DialogPrimitive.Overlay className="fixed inset-0 z-40 bg-indigo-deep/45" />
      <DialogPrimitive.Content
        className={cn(
          "fixed z-50 bg-surface shadow-xl focus:outline-none",
          side === "left"
            ? "inset-y-0 left-0 w-72 max-w-[85vw]"
            : "left-1/2 top-1/2 w-[min(92vw,30rem)] -translate-x-1/2 -translate-y-1/2 rounded-lg border border-line",
          className,
        )}
      >
        {side !== "left" && (
          <div className="flex items-start justify-between gap-4 border-b border-line px-5 py-4">
            <div className="grid gap-1">
              <DialogPrimitive.Title className="text-lg font-semibold">{title}</DialogPrimitive.Title>
              {description && (
                <DialogPrimitive.Description className="text-sm text-ink-muted">
                  {description}
                </DialogPrimitive.Description>
              )}
            </div>
            <DialogPrimitive.Close
              className="rounded-sm p-1 text-ink-muted hover:bg-greige hover:text-ink"
              aria-label="Close"
            >
              <X className="size-4" />
            </DialogPrimitive.Close>
          </div>
        )}
        {side === "left" && <DialogPrimitive.Title className="sr-only">{title}</DialogPrimitive.Title>}
        {side === "left" && description && (
          <DialogPrimitive.Description className="sr-only">{description}</DialogPrimitive.Description>
        )}
        <div className={side === "left" ? "h-full" : "px-5 py-4"}>{children}</div>
      </DialogPrimitive.Content>
    </DialogPrimitive.Portal>
  );
}
