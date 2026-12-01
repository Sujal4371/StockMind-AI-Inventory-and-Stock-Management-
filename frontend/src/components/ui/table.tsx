import * as React from "react";

import { cn } from "@/lib/utils";

export function Table({ className, ...props }: React.TableHTMLAttributes<HTMLTableElement>) {
  return (
    <div className="w-full overflow-x-auto">
      <table className={cn("w-full border-collapse text-sm", className)} {...props} />
    </div>
  );
}

export function Th({ className, ...props }: React.ThHTMLAttributes<HTMLTableCellElement>) {
  return (
    <th
      scope="col"
      className={cn(
        "border-b border-line-strong px-3 py-2 text-left text-xs font-semibold text-ink-muted",
        className,
      )}
      {...props}
    />
  );
}

export function Td({ className, ...props }: React.TdHTMLAttributes<HTMLTableCellElement>) {
  return <td className={cn("border-b border-line px-3 py-2.5 align-middle", className)} {...props} />;
}

export function Pagination({
  page,
  pages,
  total,
  onPage,
  noun,
}: {
  page: number;
  pages: number;
  total: number;
  onPage: (page: number) => void;
  noun: string;
}) {
  return (
    <div className="flex items-center justify-between gap-3 pt-3 text-sm text-ink-muted">
      <span className="tabular">
        {total} {noun}
        {total === 1 ? "" : "s"}
      </span>
      {pages > 1 && (
        <div className="flex items-center gap-2">
          <button
            type="button"
            className="rounded-md border border-line-strong px-2.5 py-1 hover:bg-greige disabled:opacity-50"
            onClick={() => onPage(page - 1)}
            disabled={page <= 1}
          >
            Previous
          </button>
          <span className="tabular">
            Page {page} of {pages}
          </span>
          <button
            type="button"
            className="rounded-md border border-line-strong px-2.5 py-1 hover:bg-greige disabled:opacity-50"
            onClick={() => onPage(page + 1)}
            disabled={page >= pages}
          >
            Next
          </button>
        </div>
      )}
    </div>
  );
}
