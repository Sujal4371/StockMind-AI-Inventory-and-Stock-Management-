"use client";

import * as DropdownMenu from "@radix-ui/react-dropdown-menu";
import { ChevronDown, LogOut, Menu, Settings } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Alert, Skeleton } from "@/components/ui/feedback";
import { Button } from "@/components/ui/button";
import { CURRENT_PHASE, MODULES } from "@/components/navigation";
import { api, ApiError, setSessionExpiredHandler } from "@/lib/api/client";
import { ROLE_LABELS, type MeOut, type OrgSettingsOut } from "@/lib/api/types";
import { hasPermission, useSession, useSignOut } from "@/lib/session";
import { cn, initials, setDisplayTimeZone } from "@/lib/utils";

function Brand() {
  return (
    <Link href="/dashboard" className="flex items-center gap-2.5 px-5 py-5 text-white">
      <span aria-hidden className="grid size-8 place-items-center rounded-md bg-white/10 text-sm font-semibold">
        SM
      </span>
      <span className="text-[1.0625rem] font-semibold tracking-[-0.01em]">StockMind</span>
    </Link>
  );
}

function NavLinks({ me, onNavigate }: { me: MeOut; onNavigate?: () => void }) {
  const pathname = usePathname();
  return (
    <nav aria-label="Main" className="grid gap-0.5 px-3">
      {MODULES.filter((m) => !m.permission || hasPermission(me, m.permission)).map((m) => {
        const active = pathname === m.href || pathname.startsWith(`${m.href}/`);
        const upcoming = m.phase > CURRENT_PHASE;
        const Icon = m.icon;
        return (
          <Link
            key={m.href}
            href={m.href}
            onClick={onNavigate}
            aria-current={active ? "page" : undefined}
            className={cn(
              "group flex items-center gap-3 rounded-md px-2.5 py-2 text-sm transition-colors",
              active ? "bg-white/12 text-white" : "text-indigo-ink hover:bg-white/6 hover:text-white",
            )}
          >
            <Icon className={cn("size-4 shrink-0", active ? "text-turmeric-bright" : "opacity-80")} aria-hidden />
            <span className="flex-1">{m.label}</span>
            {upcoming && (
              <span className="text-xs text-indigo-ink/60" title={`Built in Phase ${m.phase}`}>
                Phase {m.phase}
              </span>
            )}
          </Link>
        );
      })}
    </nav>
  );
}

function Sidebar({ me, onNavigate }: { me: MeOut; onNavigate?: () => void }) {
  return (
    <div className="relative flex h-full flex-col bg-indigo-deep">
      <Brand />
      <NavLinks me={me} onNavigate={onNavigate} />
      <div className="mt-auto px-5 py-4 text-xs leading-relaxed text-indigo-ink/70">
        {me.organization.name}
        {me.organization.is_demo && <span className="block text-turmeric-bright">Demo organisation: synthetic data</span>}
      </div>
      <div aria-hidden className="selvedge absolute inset-y-0 right-0 w-1" />
    </div>
  );
}

function UserMenu({ me }: { me: MeOut }) {
  const signOut = useSignOut();
  return (
    <DropdownMenu.Root>
      <DropdownMenu.Trigger className="flex items-center gap-2.5 rounded-md py-1 pl-1 pr-2 text-left hover:bg-greige">
        <span
          aria-hidden
          className="grid size-8 place-items-center rounded-full bg-indigo-soft text-xs font-semibold text-indigo"
        >
          {initials(me.user.full_name)}
        </span>
        <span className="hidden sm:grid">
          <span className="text-sm font-medium leading-tight">{me.user.full_name}</span>
          <span className="text-xs leading-tight text-ink-muted">{ROLE_LABELS[me.user.role]}</span>
        </span>
        <ChevronDown className="size-4 text-ink-muted" aria-hidden />
      </DropdownMenu.Trigger>
      <DropdownMenu.Portal>
        <DropdownMenu.Content
          align="end"
          sideOffset={6}
          className="z-50 min-w-56 rounded-md border border-line bg-surface p-1 shadow-lg"
        >
          <div className="px-2.5 py-2 text-sm">
            <p className="font-medium">{me.user.full_name}</p>
            <p className="text-ink-muted">{me.user.email}</p>
          </div>
          <DropdownMenu.Separator className="my-1 h-px bg-line" />
          <DropdownMenu.Item asChild>
            <Link
              href="/settings"
              className="flex cursor-pointer items-center gap-2 rounded-sm px-2.5 py-2 text-sm outline-none data-[highlighted]:bg-greige"
            >
              <Settings className="size-4" aria-hidden /> Settings
            </Link>
          </DropdownMenu.Item>
          <DropdownMenu.Item
            onSelect={() => void signOut()}
            className="flex cursor-pointer items-center gap-2 rounded-sm px-2.5 py-2 text-sm outline-none data-[highlighted]:bg-greige"
          >
            <LogOut className="size-4" aria-hidden /> Sign out
          </DropdownMenu.Item>
        </DropdownMenu.Content>
      </DropdownMenu.Portal>
    </DropdownMenu.Root>
  );
}

function ShellSkeleton() {
  return (
    <div className="flex min-h-dvh">
      <div className="hidden w-64 bg-indigo-deep lg:block" />
      <div className="flex-1 p-8">
        <Skeleton className="h-7 w-48" />
        <Skeleton className="mt-6 h-40 w-full max-w-4xl" />
      </div>
    </div>
  );
}

export function AppShell({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const pathname = usePathname();
  const session = useSession();
  const [menuOpen, setMenuOpen] = useState(false);
  const orgSettings = useQuery({
    queryKey: ["settings"],
    queryFn: () => api<OrgSettingsOut>("/settings"),
    enabled: session.isSuccess,
    staleTime: 300_000,
  });
  // Set before the page below renders, so its dates use the organisation's time zone.
  if (orgSettings.data) setDisplayTimeZone(orgSettings.data.settings.timezone);

  useEffect(() => {
    setSessionExpiredHandler(() => router.replace(`/login?expired=1&next=${encodeURIComponent(pathname)}`));
    return () => setSessionExpiredHandler(null);
  }, [router, pathname]);

  const unauthorised = session.error instanceof ApiError && session.error.status === 401;
  useEffect(() => {
    if (unauthorised) router.replace(`/login?next=${encodeURIComponent(pathname)}`);
  }, [unauthorised, router, pathname]);

  if (session.isPending || unauthorised) return <ShellSkeleton />;
  if (session.isError) {
    return (
      <main className="mx-auto max-w-lg p-8">
        <Alert tone="danger" title="StockMind couldn't load your workspace">
          {session.error.message}
          <div className="mt-3">
            <Button size="sm" variant="secondary" onClick={() => void session.refetch()}>
              Try again
            </Button>
          </div>
        </Alert>
      </main>
    );
  }

  const me = session.data;
  return (
    <div className="flex min-h-dvh">
      <a
        href="#main"
        className="sr-only focus:not-sr-only focus:fixed focus:left-3 focus:top-3 focus:z-50 focus:rounded-md focus:bg-surface focus:px-3 focus:py-2"
      >
        Skip to content
      </a>
      <aside className="sticky top-0 hidden h-dvh w-64 shrink-0 lg:block">
        <Sidebar me={me} />
      </aside>
      <Dialog open={menuOpen} onOpenChange={setMenuOpen}>
        <DialogContent side="left" title="Navigation">
          <Sidebar me={me} onNavigate={() => setMenuOpen(false)} />
        </DialogContent>
      </Dialog>
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-30 flex h-14 items-center gap-3 border-b border-line bg-surface/95 px-4 backdrop-blur sm:px-6">
          <button
            type="button"
            className="rounded-md p-2 text-ink-muted hover:bg-greige lg:hidden"
            onClick={() => setMenuOpen(true)}
            aria-label="Open navigation"
          >
            <Menu className="size-5" />
          </button>
          <span className="truncate text-sm text-ink-muted lg:hidden">{me.organization.name}</span>
          <div className="ml-auto">
            <UserMenu me={me} />
          </div>
        </header>
        <main id="main" className="w-full max-w-6xl flex-1 px-4 py-6 sm:px-8 sm:py-8">
          {children}
        </main>
      </div>
    </div>
  );
}
