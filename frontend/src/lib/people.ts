"use client";

import { useQuery } from "@tanstack/react-query";
import { useCallback, useMemo } from "react";

import { api } from "@/lib/api/client";
import type { UserDirectoryEntry } from "@/lib/api/types";
import { useSession } from "@/lib/session";

export const DIRECTORY_QUERY_KEY = ["user-directory"] as const;

/** Turns user IDs into names, from the organisation's directory (names and roles only). */
export function usePeople() {
  const { data: me } = useSession();
  const directory = useQuery({
    queryKey: DIRECTORY_QUERY_KEY,
    queryFn: () => api<UserDirectoryEntry[]>("/users/directory"),
    staleTime: 5 * 60_000,
  });
  const byId = useMemo(() => new Map((directory.data ?? []).map((u) => [u.id, u])), [directory.data]);
  return useCallback(
    (id: string | null | undefined): string => {
      if (!id) return "—";
      const person = byId.get(id);
      if (!person) return directory.isPending ? "…" : "Unknown user";
      const name = person.is_active ? person.full_name : `${person.full_name} (deactivated)`;
      return id === me?.user.id ? `${name} (you)` : name;
    },
    [byId, directory.isPending, me?.user.id],
  );
}
