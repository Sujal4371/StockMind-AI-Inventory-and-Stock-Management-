"use client";

import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useMemo, useState } from "react";

import { RequisitionStatusBadge } from "@/components/domain/badges";
import { ItemSelect, SupplierSelect } from "@/components/domain/pickers";
import { QueryState } from "@/components/domain/states";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Alert, Badge, Panel } from "@/components/ui/feedback";
import { Field, Input, Select } from "@/components/ui/form";
import { Pagination, Table, Td, Th } from "@/components/ui/table";
import { api, newIdempotencyKey } from "@/lib/api/client";
import { REQUISITION_STATUS_LABELS, type Page, type RequisitionOut, type RequisitionStatus } from "@/lib/api/types";
import { isValidQty } from "@/lib/format";
import { hasPermission, useSession } from "@/lib/session";
import { formatDate } from "@/lib/utils";

interface Line {
  key: number;
  itemId: string;
  quantity: string;
  supplierId: string;
}
let nextKey = 1;

function NewRequisitionDialog({ onOpenChange }: { onOpenChange: (v: boolean) => void }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [neededBy, setNeededBy] = useState("");
  const [notes, setNotes] = useState("");
  const [lines, setLines] = useState<Line[]>([{ key: nextKey++, itemId: "", quantity: "", supplierId: "" }]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const idempotencyKey = useMemo(() => newIdempotencyKey(), []);
  const update = (key: number, patch: Partial<Line>) => setLines((ls) => ls.map((l) => (l.key === key ? { ...l, ...patch } : l)));

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    const filled = lines.filter((l) => l.itemId || l.quantity);
    if (filled.length === 0) return setError("Add at least one item.");
    if (filled.some((l) => !l.itemId || !isValidQty(l.quantity))) return setError("Every line needs an item and a quantity above zero.");
    setBusy(true);
    setError(null);
    try {
      const pr = await api<RequisitionOut>("/procurement/requisitions", {
        method: "POST",
        idempotencyKey,
        body: {
          needed_by: neededBy || null,
          notes: notes.trim() || null,
          lines: filled.map((l) => ({ item_id: l.itemId, quantity: l.quantity, suggested_supplier_id: l.supplierId || null })),
        },
      });
      await queryClient.invalidateQueries({ queryKey: ["requisitions"] });
      onOpenChange(false);
      router.push(`/procurement/requisitions/${pr.id}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "The requisition couldn't be created.");
      setBusy(false);
    }
  }

  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent
        title="New purchase requisition"
        description="Ask for materials to be bought. It's saved as a draft; submit it when ready and an approver decides."
        className="max-h-[92vh] w-[min(96vw,46rem)] overflow-y-auto"
      >
        <form onSubmit={submit} className="grid gap-4" noValidate>
          {error && <Alert tone="danger">{error}</Alert>}
          <div className="grid gap-4 sm:grid-cols-2">
            <Field id="pr-needed" label="Needed by (optional)">
              <Input type="date" value={neededBy} onChange={(e) => setNeededBy(e.target.value)} />
            </Field>
            <Field id="pr-notes" label="Reason or notes (optional)">
              <Input value={notes} onChange={(e) => setNotes(e.target.value)} />
            </Field>
          </div>
          {lines.map((l) => (
            <div key={l.key} className="grid gap-2 rounded-md border border-line p-3 sm:grid-cols-[minmax(0,2fr)_7rem_minmax(0,1.4fr)_auto]">
              <ItemSelect aria-label="Item" value={l.itemId} onChange={(v) => update(l.key, { itemId: v })} types={["raw_material", "packaging", "consumable", "semi_finished"]} />
              <Input aria-label="Quantity" placeholder="Qty" inputMode="decimal" value={l.quantity} onChange={(e) => update(l.key, { quantity: e.target.value })} />
              <SupplierSelect aria-label="Suggested supplier" value={l.supplierId} onChange={(v) => update(l.key, { supplierId: v })} placeholder="Any supplier" />
              <Button type="button" variant="ghost" aria-label="Remove line" disabled={lines.length === 1} onClick={() => setLines((ls) => ls.filter((x) => x.key !== l.key))}>
                <Trash2 aria-hidden />
              </Button>
            </div>
          ))}
          <div className="flex flex-wrap justify-between gap-3">
            <Button type="button" variant="secondary" size="sm" onClick={() => setLines((ls) => [...ls, { key: nextKey++, itemId: "", quantity: "", supplierId: "" }])}>
              <Plus aria-hidden /> Line
            </Button>
            <div className="flex gap-3">
              <Button type="button" variant="secondary" onClick={() => onOpenChange(false)}>
                Cancel
              </Button>
              <Button type="submit" loading={busy}>
                Save draft
              </Button>
            </div>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

export function RequisitionsView() {
  const { data: me } = useSession();
  const canCreate = hasPermission(me, "requisition.create");
  const [page, setPage] = useState(1);
  const [status, setStatus] = useState<RequisitionStatus | "">("");
  const [mine, setMine] = useState(false);
  const [creating, setCreating] = useState(false);
  const params = new URLSearchParams({ page: String(page), page_size: "25" });
  if (status) params.set("status", status);
  if (mine) params.set("mine", "true");
  const prs = useQuery({
    queryKey: ["requisitions", params.toString()],
    queryFn: () => api<Page<RequisitionOut>>(`/procurement/requisitions?${params}`),
    placeholderData: keepPreviousData,
  });

  return (
    <Panel
      title="Purchase requisitions"
      description="Requests to buy. An approver other than the requester decides; approved requisitions become one draft PO per supplier."
      actions={
        canCreate && (
          <Button onClick={() => setCreating(true)}>
            <Plus aria-hidden /> New requisition
          </Button>
        )
      }
    >
      <div className="mb-4 grid gap-3 sm:grid-cols-3">
        <Select aria-label="Status" value={status} onChange={(e) => { setStatus(e.target.value as RequisitionStatus | ""); setPage(1); }}>
          <option value="">Any status</option>
          {(Object.keys(REQUISITION_STATUS_LABELS) as RequisitionStatus[]).map((s) => (
            <option key={s} value={s}>
              {REQUISITION_STATUS_LABELS[s]}
            </option>
          ))}
        </Select>
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={mine} onChange={(e) => { setMine(e.target.checked); setPage(1); }} /> Only mine
        </label>
      </div>
      <QueryState query={prs} what="Requisitions" isEmpty={(d) => d.items.length === 0} empty="No requisitions yet.">
        {(data) => (
          <>
            <Table>
              <thead>
                <tr>
                  <Th>Number</Th>
                  <Th>Status</Th>
                  <Th>Items</Th>
                  <Th>Needed by</Th>
                  <Th>Raised</Th>
                </tr>
              </thead>
              <tbody>
                {data.items.map((pr) => (
                  <tr key={pr.id}>
                    <Td>
                      <Link href={`/procurement/requisitions/${pr.id}`} className="font-medium text-indigo hover:underline">
                        {pr.number}
                      </Link>
                      {pr.source === "alert" && <Badge tone="warning" className="ml-2">From alert</Badge>}
                    </Td>
                    <Td>
                      <RequisitionStatusBadge status={pr.status} />
                    </Td>
                    <Td className="text-ink-muted">
                      {pr.lines.map((l) => l.item.sku).slice(0, 3).join(", ")}
                      {pr.lines.length > 3 && ` +${pr.lines.length - 3}`}
                    </Td>
                    <Td className="tabular">{formatDate(pr.needed_by)}</Td>
                    <Td className="tabular text-ink-muted">{formatDate(pr.created_at)}</Td>
                  </tr>
                ))}
              </tbody>
            </Table>
            <Pagination page={data.page} pages={data.pages} total={data.total} onPage={setPage} noun="requisition" />
          </>
        )}
      </QueryState>
      {creating && <NewRequisitionDialog onOpenChange={setCreating} />}
    </Panel>
  );
}
