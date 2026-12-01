"use client";

import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";

import { ProductionStatusBadge, SourceBadge } from "@/components/domain/badges";
import { ItemSelect, LineSelect, useLines, WarehouseSelect } from "@/components/domain/pickers";
import { QueryState } from "@/components/domain/states";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Alert, Panel } from "@/components/ui/feedback";
import { Field, Input, Select } from "@/components/ui/form";
import { Pagination, Table, Td, Th } from "@/components/ui/table";
import { api } from "@/lib/api/client";
import { PRODUCTION_STATUS_LABELS, type Page, type ProductionOrderOut, type ProductionStatus } from "@/lib/api/types";
import { addDaysISO, formatQty, isValidQty, todayISO } from "@/lib/format";
import { hasPermission, useSession } from "@/lib/session";
import { formatDate } from "@/lib/utils";

function NewOrderDialog({ onOpenChange }: { onOpenChange: (v: boolean) => void }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [item, setItem] = useState("");
  const [line, setLine] = useState("");
  const [warehouse, setWarehouse] = useState("");
  const [quantity, setQuantity] = useState("");
  const [start, setStart] = useState(addDaysISO(todayISO(), 1));
  const [end, setEnd] = useState(addDaysISO(todayISO(), 6));
  const [priority, setPriority] = useState("3");
  const [draft, setDraft] = useState(false);
  const [notes, setNotes] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!item || !line || !warehouse) return setError("Choose the product, the line and the warehouse.");
    if (!isValidQty(quantity)) return setError("Enter a quantity above zero.");
    if (end < start) return setError("The end date can't be before the start.");
    setBusy(true);
    setError(null);
    try {
      const order = await api<ProductionOrderOut>("/production/orders", {
        method: "POST",
        body: {
          item_id: item,
          line_id: line,
          warehouse_id: warehouse,
          quantity,
          planned_start: start,
          planned_end: end,
          priority: Number(priority),
          notes: notes.trim() || null,
          as_draft: draft,
        },
      });
      await queryClient.invalidateQueries({ queryKey: ["production-orders"] });
      onOpenChange(false);
      router.push(`/production/orders/${order.id}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "The order couldn't be created.");
      setBusy(false);
    }
  }
  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent title="New production order" description="Releasing it later freezes the current BOM and reserves the materials that are available." className="max-h-[92vh] w-[min(96vw,40rem)] overflow-y-auto">
        <form onSubmit={submit} className="grid gap-4" noValidate>
          {error && <Alert tone="danger">{error}</Alert>}
          <Field id="mo-item" label="Product">
            <ItemSelect value={item} onChange={setItem} types={["finished_good", "semi_finished"]} placeholder="Choose what to make" />
          </Field>
          <div className="grid gap-4 sm:grid-cols-2">
            <Field id="mo-line" label="Line">
              <LineSelect value={line} onChange={setLine} />
            </Field>
            <Field id="mo-wh" label="Warehouse" hint="Materials come from here; output goes here.">
              <WarehouseSelect value={warehouse} onChange={setWarehouse} />
            </Field>
            <Field id="mo-qty" label="Quantity">
              <Input inputMode="decimal" value={quantity} onChange={(e) => setQuantity(e.target.value)} />
            </Field>
            <Field id="mo-priority" label="Priority">
              <Select value={priority} onChange={(e) => setPriority(e.target.value)}>
                <option value="1">1 — most urgent</option>
                <option value="2">2</option>
                <option value="3">3 — normal</option>
                <option value="4">4</option>
                <option value="5">5 — whenever possible</option>
              </Select>
            </Field>
            <Field id="mo-start" label="Planned start">
              <Input type="date" value={start} onChange={(e) => setStart(e.target.value)} />
            </Field>
            <Field id="mo-end" label="Planned end">
              <Input type="date" value={end} onChange={(e) => setEnd(e.target.value)} />
            </Field>
          </div>
          <Field id="mo-notes" label="Notes (optional)">
            <Input value={notes} onChange={(e) => setNotes(e.target.value)} />
          </Field>
          <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" checked={draft} onChange={(e) => setDraft(e.target.checked)} /> Save as draft (not yet planned)
          </label>
          <div className="flex justify-end gap-3">
            <Button type="button" variant="secondary" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" loading={busy}>
              Create order
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

const OPEN: ProductionStatus[] = ["draft", "planned", "released", "in_progress"];

export function ProductionOrdersView() {
  const { data: me } = useSession();
  const canWrite = hasPermission(me, "production.write");
  const lines = useLines();
  const [page, setPage] = useState(1);
  const [status, setStatus] = useState<ProductionStatus | "open" | "">("open");
  const [line, setLine] = useState("");
  const [q, setQ] = useState("");
  const [creating, setCreating] = useState(false);
  const params = new URLSearchParams({ page: String(page), page_size: "25" });
  (status === "open" ? OPEN : status ? [status] : []).forEach((s) => params.append("status", s));
  if (line) params.set("line_id", line);
  if (q) params.set("q", q);
  const orders = useQuery({
    queryKey: ["production-orders", params.toString()],
    queryFn: () => api<Page<ProductionOrderOut>>(`/production/orders?${params}`),
    placeholderData: keepPreviousData,
  });

  return (
    <Panel
      title="Production orders"
      description="Sorted by planned start, then priority."
      actions={
        canWrite && (
          <Button onClick={() => setCreating(true)}>
            <Plus aria-hidden /> New order
          </Button>
        )
      }
    >
      <div className="mb-4 grid gap-3 sm:grid-cols-3">
        <Input type="search" placeholder="Order number" aria-label="Search order number" value={q} onChange={(e) => { setQ(e.target.value); setPage(1); }} />
        <Select aria-label="Status" value={status} onChange={(e) => { setStatus(e.target.value as ProductionStatus | "open" | ""); setPage(1); }}>
          <option value="open">Open orders</option>
          <option value="">All orders</option>
          {(Object.keys(PRODUCTION_STATUS_LABELS) as ProductionStatus[]).map((s) => (
            <option key={s} value={s}>
              {PRODUCTION_STATUS_LABELS[s]}
            </option>
          ))}
        </Select>
        <Select aria-label="Line" value={line} onChange={(e) => { setLine(e.target.value); setPage(1); }}>
          <option value="">All lines</option>
          {lines.data?.map((l) => (
            <option key={l.id} value={l.id}>
              {l.code} — {l.name}
            </option>
          ))}
        </Select>
      </div>
      <QueryState query={orders} what="Production orders" isEmpty={(d) => d.items.length === 0} empty="No production orders match.">
        {(data) => (
          <>
            <Table>
              <thead>
                <tr>
                  <Th>Order</Th>
                  <Th>Product</Th>
                  <Th>Line</Th>
                  <Th>Status</Th>
                  <Th className="text-right">Done / planned</Th>
                  <Th>Window</Th>
                  <Th className="text-right">Priority</Th>
                </tr>
              </thead>
              <tbody>
                {data.items.map((o) => (
                  <tr key={o.id}>
                    <Td>
                      <Link href={`/production/orders/${o.id}`} className="font-medium text-indigo hover:underline">
                        {o.number}
                      </Link>{" "}
                      <SourceBadge source={o.data_source} />
                    </Td>
                    <Td>
                      {o.item.sku}
                      <p className="text-xs text-ink-muted">{o.item.name}</p>
                    </Td>
                    <Td>{o.line.code}</Td>
                    <Td>
                      <ProductionStatusBadge status={o.status} />
                    </Td>
                    <Td className="tabular text-right">
                      {formatQty(o.quantity_completed)} / {formatQty(o.quantity, o.item.uom)}
                    </Td>
                    <Td className="tabular whitespace-nowrap">
                      {formatDate(o.planned_start)} – {formatDate(o.planned_end)}
                    </Td>
                    <Td className="tabular text-right">{o.priority}</Td>
                  </tr>
                ))}
              </tbody>
            </Table>
            <Pagination page={data.page} pages={data.pages} total={data.total} onPage={setPage} noun="order" />
          </>
        )}
      </QueryState>
      {creating && <NewOrderDialog onOpenChange={setCreating} />}
    </Panel>
  );
}
