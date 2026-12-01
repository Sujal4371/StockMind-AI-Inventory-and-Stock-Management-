"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Factory, PackagePlus } from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useMemo, useState } from "react";

import { ActionDialog } from "@/components/domain/action-dialog";
import { ProductionStatusBadge, SourceBadge } from "@/components/domain/badges";
import { invalidateStock } from "@/components/domain/movement-dialog";
import { Facts, QueryState } from "@/components/domain/states";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Alert, Badge, Panel } from "@/components/ui/feedback";
import { Field, Input } from "@/components/ui/form";
import { Table, Td, Th } from "@/components/ui/table";
import { api, newIdempotencyKey } from "@/lib/api/client";
import type { ProductionOrderOut, RequirementsOut } from "@/lib/api/types";
import { formatQty, isValidQty } from "@/lib/format";
import { cn, formatDate, formatDateTime } from "@/lib/utils";

type Transition = "plan" | "release" | "reserve" | "start" | "complete" | "cancel";

const COPY: Record<Transition, { label: string; title: string; description?: string; comment: "none" | "optional" | "required"; danger?: boolean }> = {
  plan: { label: "Plan", title: "Move to planned?", comment: "none" },
  release: {
    label: "Release",
    title: "Release this order?",
    comment: "none",
    description: "Freezes the active BOM onto the order and reserves the materials that are free now. Later BOM changes won't affect it.",
  },
  reserve: { label: "Reserve stock", title: "Reserve newly available stock?", comment: "none", description: "Tops up reservations for what is still needed." },
  start: { label: "Start", title: "Mark as in progress?", comment: "none" },
  complete: {
    label: "Complete",
    title: "Complete this order?",
    comment: "optional",
    description: "Closes the order at the quantity reported so far. Unused reservations are released.",
  },
  cancel: { label: "Cancel order", title: "Cancel this order?", comment: "optional", danger: true, description: "Any reservations are released." },
};

function OutputDialog({ order, onOpenChange }: { order: ProductionOrderOut; onOpenChange: (v: boolean) => void }) {
  const queryClient = useQueryClient();
  const remaining = Number(order.quantity) - Number(order.quantity_completed);
  const [quantity, setQuantity] = useState("");
  const [backflush, setBackflush] = useState(true);
  const [notes, setNotes] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const idempotencyKey = useMemo(() => newIdempotencyKey(), []);
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!isValidQty(quantity)) return setError("Enter a quantity above zero.");
    setBusy(true);
    setError(null);
    try {
      await api(`/production/orders/${order.id}/output`, {
        method: "POST",
        idempotencyKey,
        body: { version: order.version, quantity, backflush, notes: notes.trim() || null },
      });
      await queryClient.invalidateQueries({ queryKey: ["production-order", order.id] });
      await queryClient.invalidateQueries({ queryKey: ["production-orders"] });
      invalidateStock(queryClient);
      onOpenChange(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "The output couldn't be posted.");
    } finally {
      setBusy(false);
    }
  }
  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent title={`Report output for ${order.number}`} description={`${formatQty(remaining, order.item.uom)} still to make. Output goes into ${order.warehouse.code}.`}>
        <form onSubmit={submit} className="grid gap-4" noValidate>
          {error && <Alert tone="danger">{error}</Alert>}
          <Field id="out-qty" label={`Good units made (${order.item.uom})`}>
            <Input inputMode="decimal" value={quantity} onChange={(e) => setQuantity(e.target.value)} />
          </Field>
          <label className="flex items-start gap-2 text-sm">
            <input type="checkbox" className="mt-1" checked={backflush} onChange={(e) => setBackflush(e.target.checked)} />
            Also consume the components per the BOM (backflush), drawing on this order&apos;s reservations first
          </label>
          <Field id="out-notes" label="Notes (optional)">
            <Input value={notes} onChange={(e) => setNotes(e.target.value)} />
          </Field>
          <div className="flex justify-end gap-3">
            <Button type="button" variant="secondary" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" loading={busy}>
              Post output
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function ConsumeDialog({ order, onOpenChange }: { order: ProductionOrderOut; onOpenChange: (v: boolean) => void }) {
  const queryClient = useQueryClient();
  const [qty, setQty] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const idempotencyKey = useMemo(() => newIdempotencyKey(), []);
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    const lines = Object.entries(qty)
      .filter(([, v]) => v.trim())
      .map(([item_id, quantity]) => ({ item_id, quantity: quantity.trim() }));
    if (lines.length === 0) return setError("Enter what was used on at least one component.");
    if (lines.some((l) => !isValidQty(l.quantity))) return setError("Quantities must be above zero, with up to 4 decimals.");
    setBusy(true);
    setError(null);
    try {
      await api(`/production/orders/${order.id}/consume`, { method: "POST", idempotencyKey, body: { version: order.version, lines } });
      await queryClient.invalidateQueries({ queryKey: ["production-order", order.id] });
      invalidateStock(queryClient);
      onOpenChange(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "The consumption couldn't be posted.");
    } finally {
      setBusy(false);
    }
  }
  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent title={`Record material used on ${order.number}`} description="For components issued by hand rather than backflushed." className="max-h-[92vh] w-[min(96vw,40rem)] overflow-y-auto">
        <form onSubmit={submit} className="grid gap-3" noValidate>
          {error && <Alert tone="danger">{error}</Alert>}
          {order.materials.map((m) => (
            <div key={m.item.id} className="grid items-center gap-2 sm:grid-cols-[minmax(0,1fr)_9rem]">
              <span className="text-sm">
                <span className="font-medium">{m.item.sku}</span>{" "}
                <span className="text-ink-muted">· still needed {formatQty(m.still_needed, m.item.uom)}</span>
              </span>
              <Input aria-label={`Used ${m.item.sku}`} inputMode="decimal" value={qty[m.item.id] ?? ""} onChange={(e) => setQty((q) => ({ ...q, [m.item.id]: e.target.value }))} />
            </div>
          ))}
          <div className="flex justify-end gap-3 pt-2">
            <Button type="button" variant="secondary" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" loading={busy}>
              Post consumption
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function RequirementsPanel({ orderId }: { orderId: string }) {
  const req = useQuery({
    queryKey: ["production-order", orderId, "requirements"],
    queryFn: () => api<RequirementsOut>(`/production/orders/${orderId}/requirements`),
  });
  return (
    <Panel
      title="Material requirements"
      description="What the remaining quantity still needs, what is reserved or free in the order's warehouse, and what open purchase orders will bring before the planned start."
    >
      <QueryState query={req} what="Requirements">
        {(r) => (
          <div className="grid gap-3">
            <div className="flex flex-wrap gap-2">
              {r.lines.length > 0 &&
                (r.can_start_now ? (
                  <Badge tone="success">All materials on hand</Badge>
                ) : r.fully_covered ? (
                  <Badge tone="warning">Covered once open POs arrive</Badge>
                ) : (
                  <Badge tone="danger">Short even after open POs</Badge>
                ))}
              <span className="text-sm text-ink-muted">
                Remaining {formatQty(r.remaining_quantity)} · BOM version {r.bom_version ?? "—"} · receipts counted until {formatDate(r.receipts_counted_until)}
              </span>
            </div>
            {r.lines.length > 0 && (
              <Table>
                <thead>
                  <tr>
                    <Th>Component</Th>
                    <Th className="text-right">Per unit</Th>
                    <Th className="text-right">Still needed</Th>
                    <Th className="text-right">Reserved</Th>
                    <Th className="text-right">Free</Th>
                    <Th className="text-right">Short now</Th>
                    <Th className="text-right">On order</Th>
                    <Th className="text-right">Net need</Th>
                  </tr>
                </thead>
                <tbody>
                  {r.lines.map((l) => (
                    <tr key={l.item.id}>
                      <Td>
                        <Link href={`/inventory/items/${l.item.id}`} className="font-medium text-indigo hover:underline">
                          {l.item.sku}
                        </Link>
                      </Td>
                      <Td className="tabular text-right text-ink-muted">{formatQty(l.qty_per_unit)}</Td>
                      <Td className="tabular text-right">{formatQty(l.still_needed, l.item.uom)}</Td>
                      <Td className="tabular text-right">{formatQty(l.reserved_qty)}</Td>
                      <Td className="tabular text-right">{formatQty(l.free_stock)}</Td>
                      <Td className={cn("tabular text-right", Number(l.shortfall_now) > 0 && "font-medium text-turmeric")}>{formatQty(l.shortfall_now)}</Td>
                      <Td className="tabular text-right">{formatQty(l.scheduled_receipts)}</Td>
                      <Td className={cn("tabular text-right", Number(l.net_requirement) > 0 && "font-semibold text-madder")}>{formatQty(l.net_requirement)}</Td>
                    </tr>
                  ))}
                </tbody>
              </Table>
            )}
            {r.notes.length > 0 && (
              <ul className="list-disc pl-5 text-sm text-ink-muted">
                {r.notes.map((n) => (
                  <li key={n}>{n}</li>
                ))}
              </ul>
            )}
          </div>
        )}
      </QueryState>
    </Panel>
  );
}

export function ProductionOrderView() {
  const { id } = useParams<{ id: string }>();
  const queryClient = useQueryClient();
  const [transition, setTransition] = useState<Transition | null>(null);
  const [output, setOutput] = useState(false);
  const [consume, setConsume] = useState(false);
  const order = useQuery({ queryKey: ["production-order", id], queryFn: () => api<ProductionOrderOut>(`/production/orders/${id}`) });

  return (
    <QueryState query={order} what="This production order">
      {(o) => {
        const can = (a: string) => o.allowed_actions.includes(a);
        const actions = (["plan", "release", "reserve", "start", "complete", "cancel"] as Transition[]).filter(can);
        return (
          <div className="grid gap-6">
            <Panel
              title={`${o.number} · ${o.item.name}`}
              actions={
                <div className="flex flex-wrap gap-2">
                  {can("output") && (
                    <Button onClick={() => setOutput(true)}>
                      <Factory aria-hidden /> Report output
                    </Button>
                  )}
                  {can("consume") && (
                    <Button variant="secondary" onClick={() => setConsume(true)}>
                      <PackagePlus aria-hidden /> Record material used
                    </Button>
                  )}
                  {actions.map((a) => (
                    <Button key={a} variant={a === "release" ? "primary" : a === "cancel" ? "ghost" : "secondary"} onClick={() => setTransition(a)}>
                      {COPY[a].label}
                    </Button>
                  ))}
                </div>
              }
            >
              <div className="mb-4 flex flex-wrap gap-2">
                <ProductionStatusBadge status={o.status} />
                <Badge tone="neutral">Priority {o.priority}</Badge>
                <SourceBadge source={o.data_source} />
              </div>
              <Facts
                items={[
                  ["Product", `${o.item.sku} (${o.item.uom})`],
                  ["Made / planned", `${formatQty(o.quantity_completed)} / ${formatQty(o.quantity, o.item.uom)}`],
                  ["Line", `${o.line.code} — ${o.line.name}`],
                  ["Warehouse", o.warehouse.code],
                  ["Planned window", `${formatDate(o.planned_start)} – ${formatDate(o.planned_end)}`],
                  ["Released at", formatDateTime(o.released_at)],
                  ["BOM version", o.bom_version ?? "Not frozen yet"],
                  ["Notes", o.notes ?? (o.cancel_reason ? `Cancelled: ${o.cancel_reason}` : "—")],
                ]}
              />
            </Panel>

            {o.materials.length > 0 && (
              <Panel title="Materials" description="Frozen from the BOM at release. Reserved stock is held for this order only.">
                <Table>
                  <thead>
                    <tr>
                      <Th>Component</Th>
                      <Th className="text-right">Per unit</Th>
                      <Th className="text-right">Gross need</Th>
                      <Th className="text-right">Issued</Th>
                      <Th className="text-right">Reserved</Th>
                      <Th className="text-right">Still needed</Th>
                    </tr>
                  </thead>
                  <tbody>
                    {o.materials.map((m) => (
                      <tr key={m.item.id}>
                        <Td>
                          <span className="font-medium">{m.item.sku}</span>
                          <p className="text-xs text-ink-muted">{m.item.name}</p>
                        </Td>
                        <Td className="tabular text-right text-ink-muted">{formatQty(m.qty_per_unit)}</Td>
                        <Td className="tabular text-right">{formatQty(m.gross_qty, m.item.uom)}</Td>
                        <Td className="tabular text-right">{formatQty(m.issued_qty)}</Td>
                        <Td className="tabular text-right">{formatQty(m.reserved_qty)}</Td>
                        <Td className="tabular text-right font-medium">{formatQty(m.still_needed)}</Td>
                      </tr>
                    ))}
                  </tbody>
                </Table>
              </Panel>
            )}

            {o.status !== "completed" && o.status !== "cancelled" && <RequirementsPanel orderId={o.id} />}

            {transition && (
              <ActionDialog
                open
                onOpenChange={(v) => !v && setTransition(null)}
                title={COPY[transition].title}
                description={COPY[transition].description}
                confirmLabel={COPY[transition].label}
                comment={COPY[transition].comment}
                commentLabel={transition === "cancel" ? "Reason" : "Comment"}
                danger={COPY[transition].danger}
                onConfirm={async (comment) => {
                  await api(`/production/orders/${o.id}/${transition}`, { method: "POST", body: { version: o.version, comment } });
                  await queryClient.invalidateQueries({ queryKey: ["production-order", o.id] });
                  await queryClient.invalidateQueries({ queryKey: ["production-orders"] });
                  invalidateStock(queryClient);
                }}
              />
            )}
            {output && <OutputDialog order={o} onOpenChange={setOutput} />}
            {consume && <ConsumeDialog order={o} onOpenChange={setConsume} />}
          </div>
        );
      }}
    </QueryState>
  );
}
