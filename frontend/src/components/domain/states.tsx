"use client";

import type { UseQueryResult } from "@tanstack/react-query";
import * as React from "react";

import { Button } from "@/components/ui/button";
import { Alert, Skeleton } from "@/components/ui/feedback";

/**
 * Loading, error and empty states for a query, so every screen handles all three the
 * same way. `children` renders only when data is present and not empty.
 */
export function QueryState<T>({
  query,
  what,
  isEmpty,
  empty,
  children,
  skeleton = "h-40",
}: {
  query: UseQueryResult<T>;
  what: string;
  isEmpty?: (data: T) => boolean;
  empty?: React.ReactNode;
  children: (data: T) => React.ReactNode;
  skeleton?: string;
}) {
  if (query.isPending) return <Skeleton className={`${skeleton} w-full`} />;
  if (query.isError)
    return (
      <Alert tone="danger" title={`${what} couldn't be loaded`}>
        {query.error.message}
        <div className="mt-2">
          <Button size="sm" variant="secondary" onClick={() => void query.refetch()}>
            Try again
          </Button>
        </div>
      </Alert>
    );
  if (isEmpty?.(query.data)) return <div className="py-8 text-center text-ink-muted">{empty}</div>;
  return <>{children(query.data)}</>;
}

export function ErrorText({ error }: { error: unknown }) {
  if (!error) return null;
  return <p className="text-sm text-madder">{error instanceof Error ? error.message : String(error)}</p>;
}

/** Definition list for detail headers. */
export function Facts({ items }: { items: [string, React.ReactNode][] }) {
  return (
    <dl className="grid gap-x-6 gap-y-3 sm:grid-cols-2 lg:grid-cols-4">
      {items.map(([label, value]) => (
        <div key={label} className="grid gap-0.5">
          <dt className="text-xs font-medium text-ink-muted">{label}</dt>
          <dd className="text-sm">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

export function Kpi({ label, value, hint, tone }: { label: string; value: React.ReactNode; hint?: string; tone?: "danger" | "warning" }) {
  return (
    <div className="rounded-lg border border-line bg-surface px-4 py-3">
      <p className="text-xs font-medium text-ink-muted">{label}</p>
      <p
        className={`tabular mt-1 text-2xl font-semibold ${tone === "danger" ? "text-madder" : tone === "warning" ? "text-turmeric" : ""}`}
      >
        {value}
      </p>
      {hint && <p className="mt-0.5 text-xs text-ink-muted">{hint}</p>}
    </div>
  );
}
