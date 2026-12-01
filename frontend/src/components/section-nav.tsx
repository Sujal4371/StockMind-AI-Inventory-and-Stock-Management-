"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

import { hasPermission, useSession } from "@/lib/session";
import { cn } from "@/lib/utils";

export interface SectionTab {
  href: string;
  label: string;
  permission?: string;
  /** Match only this exact path (for a module's index tab). */
  exact?: boolean;
  /** Other path prefixes that belong to this tab (e.g. detail pages). */
  also?: string[];
}

/** Tabs under a module's page header, filtered by the signed-in user's permissions. */
export function SectionNav({ label, tabs }: { label: string; tabs: SectionTab[] }) {
  const pathname = usePathname();
  const { data: me } = useSession();
  const visible = tabs.filter((t) => !t.permission || hasPermission(me, t.permission));
  const isActive = (t: SectionTab) =>
    t.exact
      ? pathname === t.href || (t.also ?? []).some((p) => pathname.startsWith(p))
      : pathname === t.href || pathname.startsWith(`${t.href}/`);
  return (
    <nav aria-label={label} className="mb-6 flex gap-1 overflow-x-auto border-b border-line">
      {visible.map((t) => {
        const active = isActive(t);
        return (
          <Link
            key={t.href}
            href={t.href}
            aria-current={active ? "page" : undefined}
            className={cn(
              "-mb-px shrink-0 border-b-2 px-3 py-2 text-sm font-medium",
              active ? "border-indigo text-indigo" : "border-transparent text-ink-muted hover:text-ink",
            )}
          >
            {t.label}
          </Link>
        );
      })}
    </nav>
  );
}
