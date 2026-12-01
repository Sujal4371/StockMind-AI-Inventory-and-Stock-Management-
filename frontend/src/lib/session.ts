"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useCallback } from "react";

import { api } from "@/lib/api/client";
import type { MeOut } from "@/lib/api/types";

export const ME_QUERY_KEY = ["me"] as const;

export function useSession() {
  return useQuery({
    queryKey: ME_QUERY_KEY,
    queryFn: () => api<MeOut>("/auth/me"),
    staleTime: 60_000,
    retry: false,
  });
}

export function hasPermission(me: MeOut | undefined, permission: string): boolean {
  return Boolean(me?.permissions.includes(permission));
}

export function useSignOut() {
  const router = useRouter();
  const queryClient = useQueryClient();
  return useCallback(async () => {
    try {
      await api("/auth/logout", { method: "POST" });
    } finally {
      queryClient.clear();
      router.replace("/login");
    }
  }, [queryClient, router]);
}

/** Only allow same-site relative paths as post-login destinations (no open redirects). */
export function safeNextPath(next: string | null | undefined): string {
  if (!next || !next.startsWith("/") || next.startsWith("//") || next.startsWith("/\\")) {
    return "/dashboard";
  }
  return next;
}
