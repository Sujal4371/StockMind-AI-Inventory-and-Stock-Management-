import { CircleCheck, Info, TriangleAlert } from "lucide-react";
import * as React from "react";

import { cn } from "@/lib/utils";

type Tone = "info" | "success" | "warning" | "danger";

const toneStyles: Record<Tone, string> = {
  info: "border-indigo/20 bg-indigo-soft text-indigo",
  success: "border-leaf/25 bg-leaf-soft text-leaf",
  warning: "border-turmeric/25 bg-turmeric-soft text-turmeric",
  danger: "border-madder/25 bg-madder-soft text-madder",
};

const toneIcon: Record<Tone, React.ComponentType<{ className?: string }>> = {
  info: Info,
  success: CircleCheck,
  warning: TriangleAlert,
  danger: TriangleAlert,
};

export function Alert({
  tone = "info",
  title,
  children,
  className,
}: {
  tone?: Tone;
  title?: string;
  children?: React.ReactNode;
  className?: string;
}) {
  const Icon = toneIcon[tone];
  return (
    <div
      role={tone === "danger" ? "alert" : "status"}
      className={cn("flex gap-3 rounded-md border px-3.5 py-3 text-sm", toneStyles[tone], className)}
    >
      <Icon className="mt-0.5 size-4 shrink-0" aria-hidden />
      <div className="grid gap-0.5">
        {title && <p className="font-semibold">{title}</p>}
        {children && <div className="text-ink">{children}</div>}
      </div>
    </div>
  );
}

export function Badge({
  tone = "neutral",
  children,
  className,
}: {
  tone?: "neutral" | "indigo" | "success" | "warning" | "danger";
  children: React.ReactNode;
  className?: string;
}) {
  const styles = {
    neutral: "bg-greige text-ink-muted border-line",
    indigo: "bg-indigo-soft text-indigo border-indigo/15",
    success: "bg-leaf-soft text-leaf border-leaf/20",
    warning: "bg-turmeric-soft text-turmeric border-turmeric/20",
    danger: "bg-madder-soft text-madder border-madder/20",
  }[tone];
  return (
    <span
      className={cn(
        "inline-flex items-center whitespace-nowrap rounded-sm border px-1.5 py-0.5 text-xs font-medium leading-none",
        styles,
        className,
      )}
    >
      {children}
    </span>
  );
}

export function Skeleton({ className }: { className?: string }) {
  return <div className={cn("animate-pulse rounded-md bg-line/70", className)} aria-hidden />;
}

export function Panel({
  title,
  description,
  actions,
  children,
  className,
}: {
  title?: string;
  description?: React.ReactNode;
  actions?: React.ReactNode;
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <section className={cn("rounded-lg border border-line bg-surface", className)}>
      {(title || actions) && (
        <header className="flex flex-wrap items-start justify-between gap-3 border-b border-line px-5 py-4">
          <div className="grid gap-1">
            {title && <h2 className="text-lg font-semibold">{title}</h2>}
            {description && <p className="max-w-prose text-sm text-ink-muted">{description}</p>}
          </div>
          {actions}
        </header>
      )}
      <div className="px-5 py-4">{children}</div>
    </section>
  );
}
