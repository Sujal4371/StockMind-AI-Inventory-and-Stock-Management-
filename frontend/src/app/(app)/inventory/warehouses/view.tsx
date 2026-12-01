"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Plus } from "lucide-react";
import { useState } from "react";

import { SourceBadge } from "@/components/domain/badges";
import { useWarehouses } from "@/components/domain/pickers";
import { QueryState } from "@/components/domain/states";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Alert, Badge, Panel } from "@/components/ui/feedback";
import { Field, Input } from "@/components/ui/form";
import { Table, Td, Th } from "@/components/ui/table";
import { api, ApiError } from "@/lib/api/client";
import type { WarehouseOut } from "@/lib/api/types";
import { hasPermission, useSession } from "@/lib/session";

function NewWarehouseDialog({ onOpenChange }: { onOpenChange: (v: boolean) => void }) {
  const queryClient = useQueryClient();
  const [code, setCode] = useState("");
  const [name, setName] = useState("");
  const [address, setAddress] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!/^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$/.test(code.trim())) return setError("Code: 1–32 letters, digits, '_' or '-'.");
    if (!name.trim()) return setError("Enter a name.");
    setBusy(true);
    setError(null);
    try {
      await api("/warehouses", { method: "POST", body: { code: code.trim(), name: name.trim(), address: address.trim() || null } });
      await queryClient.invalidateQueries({ queryKey: ["warehouses"] });
      onOpenChange(false);
    } catch (err) {
      setError(err instanceof ApiError && err.code === "DUPLICATE_CODE" ? "That code is already used." : (err as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent title="New warehouse">
        <form onSubmit={submit} className="grid gap-4" noValidate>
          {error && <Alert tone="danger">{error}</Alert>}
          <Field id="wh-code" label="Code" hint="Short and unique, e.g. PLANT or FG-PUNE">
            <Input value={code} onChange={(e) => setCode(e.target.value)} />
          </Field>
          <Field id="wh-name" label="Name">
            <Input value={name} onChange={(e) => setName(e.target.value)} />
          </Field>
          <Field id="wh-address" label="Address (optional)">
            <Input value={address} onChange={(e) => setAddress(e.target.value)} />
          </Field>
          <div className="flex justify-end gap-3">
            <Button type="button" variant="secondary" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" loading={busy}>
              Create warehouse
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function ToggleActive({ wh }: { wh: WarehouseOut }) {
  const queryClient = useQueryClient();
  const toggle = useMutation({
    mutationFn: () => api(`/warehouses/${wh.id}`, { method: "PATCH", body: { version: wh.version, is_active: !wh.is_active } }),
    onSettled: () => queryClient.invalidateQueries({ queryKey: ["warehouses"] }),
  });
  return (
    <div className="grid justify-items-end gap-1">
      <Button size="sm" variant="ghost" loading={toggle.isPending} onClick={() => toggle.mutate()}>
        {wh.is_active ? "Deactivate" : "Reactivate"}
      </Button>
      {toggle.error && <span className="text-xs text-madder">{toggle.error.message}</span>}
    </div>
  );
}

export function WarehousesView() {
  const { data: me } = useSession();
  const canWrite = hasPermission(me, "warehouses.write");
  const warehouses = useWarehouses(true);
  const [creating, setCreating] = useState(false);
  return (
    <Panel
      title="Warehouses"
      description="Inactive warehouses keep their history and can still issue stock, but can't receive any."
      actions={
        canWrite && (
          <Button onClick={() => setCreating(true)}>
            <Plus aria-hidden /> New warehouse
          </Button>
        )
      }
    >
      <QueryState query={warehouses} what="Warehouses" isEmpty={(d) => d.items.length === 0} empty="No warehouses yet.">
        {(data) => (
          <Table>
            <thead>
              <tr>
                <Th>Code</Th>
                <Th>Name</Th>
                <Th>Address</Th>
                <Th>Status</Th>
                {canWrite && <Th />}
              </tr>
            </thead>
            <tbody>
              {data.items.map((w) => (
                <tr key={w.id}>
                  <Td className="font-medium">{w.code}</Td>
                  <Td>
                    {w.name} <SourceBadge source={w.data_source} />
                  </Td>
                  <Td className="text-ink-muted">{w.address ?? "—"}</Td>
                  <Td>{w.is_active ? <Badge tone="success">Active</Badge> : <Badge>Inactive</Badge>}</Td>
                  {canWrite && (
                    <Td className="text-right">
                      <ToggleActive wh={w} />
                    </Td>
                  )}
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </QueryState>
      {creating && <NewWarehouseDialog onOpenChange={setCreating} />}
    </Panel>
  );
}
