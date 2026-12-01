"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

import { PageHeader } from "@/components/page-header";
import { hasPermission, useSession } from "@/lib/session";
import { cn } from "@/lib/utils";

const TABS = [
  { href: "/settings/organisation", label: "Organisation" },
  { href: "/settings/users", label: "Users", permission: "users.manage" },
  { href: "/settings/audit", label: "Audit log", permission: "audit.read" },
];

export default function SettingsLayout({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const { data: me } = useSession();
  const tabs = TABS.filter((t) => !t.permission || hasPermission(me, t.permission));
  return (
    <>
      <PageHeader title="Settings" description="Who works in StockMind, the rules they work under, and a record of every change." />
      <nav aria-label="Settings" className="mb-6 flex gap-1 border-b border-line">
        {tabs.map((t) => {
          const active = pathname.startsWith(t.href);
          return (
            <Link
              key={t.href}
              href={t.href}
              aria-current={active ? "page" : undefined}
              className={cn(
                "-mb-px border-b-2 px-3 py-2 text-sm font-medium",
                active ? "border-indigo text-indigo" : "border-transparent text-ink-muted hover:text-ink",
              )}
            >
              {t.label}
            </Link>
          );
        })}
      </nav>
      {children}
    </>
  );
}
