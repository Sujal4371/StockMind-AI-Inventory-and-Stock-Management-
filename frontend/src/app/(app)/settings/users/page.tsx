"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { UserPlus } from "lucide-react";
import { useMemo, useState } from "react";
import { useForm, useWatch } from "react-hook-form";
import { z } from "zod";

import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Alert, Badge, Panel, Skeleton } from "@/components/ui/feedback";
import { Field, Input, Select } from "@/components/ui/form";
import { Pagination, Table, Td, Th } from "@/components/ui/table";
import { api, ApiError, newIdempotencyKey } from "@/lib/api/client";
import { ROLE_DESCRIPTIONS, ROLE_LABELS, type Page, type UserOut, type UserRole } from "@/lib/api/types";
import { hasPermission, useSession } from "@/lib/session";
import { formatDateTime } from "@/lib/utils";
import { DIRECTORY_QUERY_KEY } from "@/lib/people";

const ROLES = Object.keys(ROLE_LABELS) as UserRole[];

const createSchema = z.object({
  full_name: z.string().trim().min(2, "Enter the person's full name."),
  email: z.string().trim().email("Enter a valid email address."),
  role: z.enum(ROLES as [UserRole, ...UserRole[]]),
  password: z.string().min(10, "Use at least 10 characters.").max(128),
});
type CreateValues = z.infer<typeof createSchema>;

function AddUserDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (v: boolean) => void }) {
  const queryClient = useQueryClient();
  // One key per dialog session: a double-click or retry can't create two users.
  const idempotencyKey = useMemo(() => newIdempotencyKey(), [open]); // eslint-disable-line react-hooks/exhaustive-deps
  const [formError, setFormError] = useState<string | null>(null);
  const { register, handleSubmit, formState, setError, reset, control } = useForm<CreateValues>({
    resolver: zodResolver(createSchema),
    defaultValues: { role: "inventory_manager" },
  });
  const role = useWatch({ control, name: "role" });

  const onSubmit = handleSubmit(async (values) => {
    setFormError(null);
    try {
      await api<UserOut>("/users", { method: "POST", body: values, idempotencyKey });
      await queryClient.invalidateQueries({ queryKey: ["users"] });
      await queryClient.invalidateQueries({ queryKey: DIRECTORY_QUERY_KEY });
      reset({ role: "inventory_manager", full_name: "", email: "", password: "" });
      onOpenChange(false);
    } catch (err) {
      if (err instanceof ApiError && err.code === "EMAIL_EXISTS") {
        setError("email", { message: "Someone already uses this email in StockMind." });
      } else if (err instanceof ApiError && err.code === "WEAK_PASSWORD") {
        setError("password", { message: err.message });
      } else {
        setFormError(err instanceof Error ? err.message : "The user couldn't be added.");
      }
    }
  });

  const e = formState.errors;
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent title="Add a user" description="They sign in with this email and the initial password you set.">
        <form onSubmit={onSubmit} className="grid gap-4" noValidate>
          {formError && <Alert tone="danger">{formError}</Alert>}
          <Field id="new-full-name" label="Full name" error={e.full_name?.message}>
            <Input autoComplete="off" {...register("full_name")} />
          </Field>
          <Field id="new-email" label="Email" error={e.email?.message}>
            <Input type="email" autoComplete="off" {...register("email")} />
          </Field>
          <Field id="new-role" label="Role" hint={ROLE_DESCRIPTIONS[role]} error={e.role?.message}>
            <Select {...register("role")}>
              {ROLES.map((r) => (
                <option key={r} value={r}>
                  {ROLE_LABELS[r]}
                </option>
              ))}
            </Select>
          </Field>
          <Field
            id="new-password"
            label="Initial password"
            hint="At least 10 characters. Share it with them privately."
            error={e.password?.message}
          >
            <Input type="password" autoComplete="new-password" {...register("password")} />
          </Field>
          <div className="flex justify-end gap-3 pt-1">
            <Button type="button" variant="secondary" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" loading={formState.isSubmitting}>
              Add user
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function RoleCell({ user, isSelf }: { user: UserOut; isSelf: boolean }) {
  const queryClient = useQueryClient();
  const change = useMutation({
    mutationFn: (role: UserRole) =>
      api<UserOut>(`/users/${user.id}`, { method: "PATCH", body: { version: user.version, role } }),
    onSettled: () =>
      Promise.all([
        queryClient.invalidateQueries({ queryKey: ["users"] }),
        queryClient.invalidateQueries({ queryKey: DIRECTORY_QUERY_KEY }),
      ]),
  });
  return (
    <div className="grid gap-1">
      <Select
        aria-label={`Role for ${user.full_name}`}
        className="h-8 w-48 text-sm"
        value={user.role}
        disabled={change.isPending || !user.is_active}
        onChange={(ev) => change.mutate(ev.target.value as UserRole)}
      >
        {ROLES.map((r) => (
          <option key={r} value={r}>
            {ROLE_LABELS[r]}
          </option>
        ))}
      </Select>
      {change.error && (
        <span className="text-xs text-madder">
          {change.error instanceof ApiError && change.error.code === "LAST_ADMIN"
            ? "Keep at least one active administrator."
            : change.error.message}
        </span>
      )}
      {isSelf && <span className="text-xs text-ink-muted">This is you</span>}
    </div>
  );
}

function StatusAction({ user, isSelf }: { user: UserOut; isSelf: boolean }) {
  const queryClient = useQueryClient();
  const toggle = useMutation({
    mutationFn: () =>
      api<UserOut>(`/users/${user.id}/${user.is_active ? "deactivate" : "reactivate"}`, {
        method: "POST",
        body: { version: user.version },
      }),
    onSettled: () =>
      Promise.all([
        queryClient.invalidateQueries({ queryKey: ["users"] }),
        queryClient.invalidateQueries({ queryKey: DIRECTORY_QUERY_KEY }),
      ]),
  });
  if (isSelf) return null;
  return (
    <div className="grid justify-items-end gap-1">
      <Button size="sm" variant={user.is_active ? "ghost" : "secondary"} loading={toggle.isPending} onClick={() => toggle.mutate()}>
        {user.is_active ? "Deactivate" : "Reactivate"}
      </Button>
      {toggle.error && <span className="text-xs text-madder">{toggle.error.message}</span>}
    </div>
  );
}

export default function UsersPage() {
  const { data: me } = useSession();
  const [page, setPage] = useState(1);
  const [query, setQuery] = useState("");
  const [adding, setAdding] = useState(false);
  const allowed = hasPermission(me, "users.manage");

  const users = useQuery({
    queryKey: ["users", page, query],
    queryFn: () =>
      api<Page<UserOut>>(`/users?page=${page}&page_size=20${query ? `&q=${encodeURIComponent(query)}` : ""}`),
    enabled: allowed,
    placeholderData: keepPreviousData,
  });

  if (!allowed) return <Alert tone="info">Only administrators can manage users.</Alert>;

  return (
    <Panel
      title="Users"
      description="Roles decide what each person can see and change. Deactivating someone signs them out everywhere."
      actions={
        <Button onClick={() => setAdding(true)}>
          <UserPlus aria-hidden /> Add user
        </Button>
      }
    >
      <div className="mb-3 max-w-xs">
        <Input
          type="search"
          placeholder="Search by name or email"
          aria-label="Search users"
          value={query}
          onChange={(ev) => {
            setQuery(ev.target.value);
            setPage(1);
          }}
        />
      </div>
      {users.isPending ? (
        <Skeleton className="h-40 w-full" />
      ) : users.isError ? (
        <Alert tone="danger" title="Users couldn't be loaded">
          {users.error.message}
        </Alert>
      ) : users.data.items.length === 0 ? (
        <p className="py-6 text-ink-muted">No users match “{query}”.</p>
      ) : (
        <>
          <Table>
            <thead>
              <tr>
                <Th>Name</Th>
                <Th>Role</Th>
                <Th>Status</Th>
                <Th>Last sign-in</Th>
                <Th className="text-right">
                  <span className="sr-only">Actions</span>
                </Th>
              </tr>
            </thead>
            <tbody>
              {users.data.items.map((u) => {
                const isSelf = u.id === me?.user.id;
                return (
                  <tr key={u.id}>
                    <Td>
                      <p className="font-medium">{u.full_name}</p>
                      <p className="text-ink-muted">{u.email}</p>
                    </Td>
                    <Td>
                      <RoleCell user={u} isSelf={isSelf} />
                    </Td>
                    <Td>
                      {u.is_active ? <Badge tone="success">Active</Badge> : <Badge tone="neutral">Deactivated</Badge>}
                    </Td>
                    <Td className="tabular text-ink-muted">{formatDateTime(u.last_login_at)}</Td>
                    <Td className="text-right">
                      <StatusAction user={u} isSelf={isSelf} />
                    </Td>
                  </tr>
                );
              })}
            </tbody>
          </Table>
          <Pagination page={users.data.page} pages={users.data.pages} total={users.data.total} onPage={setPage} noun="user" />
        </>
      )}
      <AddUserDialog open={adding} onOpenChange={setAdding} />
    </Panel>
  );
}
