"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { PackageCheck } from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useMemo, useState } from "react";

import { ActionDialog } from "@/components/domain/action-dialog";
import { POStatusBadge, SourceBadge } from "@/components/domain/badges";
import { invalidateStock } from "@/components/domain/movement-dialog";
import { WarehouseSelect } from "@/components/domain/pickers";
import { Facts, QueryState } from "@/components/domain/states";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Alert, Badge, Panel } from "@/components/ui/feedback";
import { Field, Input } from "@/components/ui/form";
import { Table, Td, Th } from "@/components/ui/table";
import { api, newIdempotencyKey } from "@/lib/api/client";
import { PO_STATUS_LABELS, type Page, type POLineOut, type POOut, type ReceiptOut, type StatusHistoryOut } from "@/lib/api/types";
import { addQty, formatQty, isValidQty, todayISO } from "@/lib/format";
import { usePeople } from "@/lib/people";
import { formatDate, formatDateTime, formatINR } from "@/lib/utils";

type Action = "approve" | "reject" | "mark-ordered" | "cancel" | "close-short" | "edit";

function ReceiveDialog({ po, onOpenChange }: { po: POOut; onOpenChange: (v: boolean) => void }) {
  const queryClient = useQueryClient();
  const open = po.lines.filter((l) => Number(l.qty_open) > 0);
  const [warehouse, setWarehouse] = useState("");
  const [date, setDate] = useState(todayISO());
  const [note, setNote] = useState("");
  const [rows, setRows] = useState<Record<string, { accepted: string; rejected: string; reason: string }>>(() =>
    Object.fromEntries(open.map((l) => [l.id, { accepted: Number(l.qty_open).toString(), rejected: "", reason: "" }])),
  );
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const idempotencyKey = useMemo(() => newIdempotencyKey(), []);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!warehouse) return setError("Choose the warehouse the goods went into.");
    const lines = [];
    for (const l of open) {
      const r = rows[l.id]!;
      const acc = r.accepted.trim() || "0";
      const rej = r.rejected.trim() || "0";
      if (!isValidQty(acc, { allowZero: true }) || !isValidQty(rej, { allowZero: true }))
        return setError(`Line ${l.line_no}: quantities must be numbers with up to 4 decimals.`);
      if (Number(acc) + Number(rej) === 0) continue;
      if (Number(rej) > 0 && !r.reason.trim()) return setError(`Line ${l.line_no}: say why goods were rejected.`);
      lines.push({
        po_line_id: l.id,
        qty_received: addQty(acc, rej), // exact decimal sum, no float rounding
        qty_accepted: acc,
        qty_rejected: rej,
        rejection_reason: Number(rej) > 0 ? r.reason.trim() : undefined,
      });
    }
    if (lines.length === 0) return setError("Enter what arrived on at least one line.");
    setBusy(true);
    setError(null);
    try {
      await api<ReceiptOut>(`/procurement/purchase-orders/${po.id}/receipts`, {
        method: "POST",
        idempotencyKey,
        body: { warehouse_id: warehouse, receipt_date: date, delivery_note_ref: note.trim() || null, lines },
      });
      await queryClient.invalidateQueries({ queryKey: ["purchase-order", po.id] });
      await queryClient.invalidateQueries({ queryKey: ["purchase-orders"] });
      await queryClient.invalidateQueries({ queryKey: ["receipts"] });
      invalidateStock(queryClient);
      onOpenChange(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "The receipt couldn't be posted.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent
        title={`Receive goods for ${po.po_number}`}
        description="Only accepted quantity is added to stock, valued at the PO price. Rejected quantity is recorded against the supplier."
        className="max-h-[92vh] w-[min(96vw,52rem)] overflow-y-auto"
      >
        <form onSubmit={submit} className="grid gap-4" noValidate>
          {error && <Alert tone="danger">{error}</Alert>}
          <div className="grid gap-4 sm:grid-cols-3">
            <Field id="grn-wh" label="Into warehouse">
              <WarehouseSelect value={warehouse} onChange={setWarehouse} />
            </Field>
            <Field id="grn-date" label="Received on">
              <Input type="date" value={date} max={todayISO()} onChange={(e) => setDate(e.target.value)} />
            </Field>
            <Field id="grn-dn" label="Delivery note (optional)">
              <Input value={note} onChange={(e) => setNote(e.target.value)} />
            </Field>
          </div>
          <Table>
            <thead>
              <tr>
                <Th>Line</Th>
                <Th className="text-right">Open</Th>
                <Th>Accepted</Th>
                <Th>Rejected</Th>
                <Th>Reason for rejection</Th>
              </tr>
            </thead>
            <tbody>
              {open.map((l) => {
                const r = rows[l.id]!;
                const set = (patch: Partial<typeof r>) => setRows((all) => ({ ...all, [l.id]: { ...r, ...patch } }));
                return (
                  <tr key={l.id}>
                    <Td>
                      <span className="font-medium">{l.item.sku}</span>
                      <p className="text-xs text-ink-muted">{l.item.name}</p>
                    </Td>
                    <Td className="tabular text-right">{formatQty(l.qty_open, l.item.uom)}</Td>
                    <Td>
                      <Input aria-label={`Accepted ${l.item.sku}`} inputMode="decimal" className="w-28" value={r.accepted} onChange={(e) => set({ accepted: e.target.value })} />
                    </Td>
                    <Td>
                      <Input aria-label={`Rejected ${l.item.sku}`} inputMode="decimal" className="w-24" value={r.rejected} onChange={(e) => set({ rejected: e.target.value })} />
                    </Td>
                    <Td>
                      <Input aria-label={`Rejection reason ${l.item.sku}`} value={r.reason} onChange={(e) => set({ reason: e.target.value })} />
                    </Td>
                  </tr>
                );
              })}
            </tbody>
          </Table>
          <div className="flex justify-end gap-3">
            <Button type="button" variant="secondary" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" loading={busy}>
              <PackageCheck aria-hidden /> Post goods receipt
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function DateDialog({ po, line, onOpenChange }: { po: POOut; line: POLineOut; onOpenChange: (v: boolean) => void }) {
  const queryClient = useQueryClient();
  const [date, setDate] = useState(line.expected_date);
  const [comment, setComment] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api(`/procurement/purchase-orders/${po.id}/lines/${line.id}/expected-date`, {
        method: "PATCH",
        body: { version: po.version, expected_date: date, comment: comment.trim() || null },
      });
      await queryClient.invalidateQueries({ queryKey: ["purchase-order", po.id] });
      await queryClient.invalidateQueries({ queryKey: ["alerts"] });
      onOpenChange(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "The date couldn't be changed.");
    } finally {
      setBusy(false);
    }
  }
  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent
        title={`New expected date for ${line.item.sku}`}
        description={line.promised_date ? `The supplier promised ${formatDate(line.promised_date)}; reliability is still measured against that.` : undefined}
      >
        <form onSubmit={submit} className="grid gap-4" noValidate>
          {error && <Alert tone="danger">{error}</Alert>}
          <Field id="exp-date" label="Expected on">
            <Input type="date" value={date} onChange={(e) => setDate(e.target.value)} />
          </Field>
          <Field id="exp-comment" label="Why (optional)">
            <Input value={comment} onChange={(e) => setComment(e.target.value)} />
          </Field>
          <div className="flex justify-end gap-3">
            <Button type="button" variant="secondary" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" loading={busy}>
              Save date
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

const ACTION_COPY: Record<Exclude<Action, "edit">, { title: string; confirm: string; comment: "none" | "optional" | "required"; danger?: boolean; description?: string }> = {
  approve: { title: "Approve this purchase order?", confirm: "Approve", comment: "optional" },
  reject: { title: "Send back to draft?", confirm: "Reject", comment: "required", danger: true, description: "The buyer sees your reason and can revise and resubmit." },
  "mark-ordered": {
    title: "Mark as ordered?",
    confirm: "Mark as ordered",
    comment: "optional",
    description: "Record that you have placed this order with the supplier yourself (by email, phone or portal). StockMind does not contact suppliers. Promised dates are fixed from now.",
  },
  cancel: { title: "Cancel this purchase order?", confirm: "Cancel order", comment: "required", danger: true, description: "This can't be undone." },
  "close-short": {
    title: "Close short?",
    confirm: "Close short",
    comment: "required",
    danger: true,
    description: "Accept what has arrived as final; the rest of each line is cancelled.",
  },
};

export function PurchaseOrderView() {
  const { id } = useParams<{ id: string }>();
  const queryClient = useQueryClient();
  const [action, setAction] = useState<Exclude<Action, "edit"> | null>(null);
  const [receiving, setReceiving] = useState(false);
  const [redating, setRedating] = useState<POLineOut | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const nameOf = usePeople();

  const po = useQuery({ queryKey: ["purchase-order", id], queryFn: () => api<POOut>(`/procurement/purchase-orders/${id}`) });
  const history = useQuery({
    queryKey: ["purchase-order", id, "history"],
    queryFn: () => api<StatusHistoryOut[]>(`/procurement/purchase-orders/${id}/history`),
  });
  const receipts = useQuery({
    queryKey: ["receipts", "po", id],
    queryFn: () => api<Page<ReceiptOut>>(`/procurement/receipts?po_id=${id}&page_size=50`),
  });
  const refresh = async () => {
    await queryClient.invalidateQueries({ queryKey: ["purchase-order", id] });
    await queryClient.invalidateQueries({ queryKey: ["purchase-orders"] });
  };
  const transition = (p: POOut, path: string) => async (comment?: string) => {
    await api(`/procurement/purchase-orders/${p.id}/${path}`, { method: "POST", body: { version: p.version, comment } });
    await refresh();
    await queryClient.invalidateQueries({ queryKey: ["alerts"] });
  };

  return (
    <QueryState query={po} what="This purchase order">
      {(p) => {
        const can = (a: string) => p.allowed_actions.includes(a);
        return (
          <div className="grid gap-6">
            <Panel
              title={`${p.po_number} · ${p.supplier.name}`}
              actions={
                <div className="flex flex-wrap gap-2">
                  {can("submit") && (
                    <Button
                      loading={submitting}
                      onClick={async () => {
                        setSubmitting(true);
                        setSubmitError(null);
                        try {
                          await transition(p, "submit")();
                        } catch (err) {
                          setSubmitError((err as Error).message);
                        } finally {
                          setSubmitting(false);
                        }
                      }}
                    >
                      Submit for approval
                    </Button>
                  )}
                  {can("approve") && <Button onClick={() => setAction("approve")}>Approve</Button>}
                  {can("reject") && (
                    <Button variant="secondary" onClick={() => setAction("reject")}>
                      Reject
                    </Button>
                  )}
                  {can("mark_ordered") && <Button onClick={() => setAction("mark-ordered")}>Mark as ordered</Button>}
                  {can("receive") && (
                    <Button onClick={() => setReceiving(true)}>
                      <PackageCheck aria-hidden /> Receive goods
                    </Button>
                  )}
                  {can("close_short") && (
                    <Button variant="secondary" onClick={() => setAction("close-short")}>
                      Close short
                    </Button>
                  )}
                  {can("cancel") && (
                    <Button variant="ghost" onClick={() => setAction("cancel")}>
                      Cancel order
                    </Button>
                  )}
                </div>
              }
            >
              {submitError && <Alert tone="danger" className="mb-4">{submitError}</Alert>}
              <div className="mb-4 flex flex-wrap gap-2">
                <POStatusBadge status={p.status} />
                {p.is_overdue && <Badge tone="danger">Overdue</Badge>}
                {p.short_closed && <Badge>Closed short</Badge>}
                {p.approval.requires_high_value_approval && (
                  <Badge tone="warning">Above {formatINR(p.approval.threshold, 0)}: owner approval</Badge>
                )}
                <SourceBadge source={p.data_source} />
              </div>
              {p.status === "pending_approval" && !can("approve") && (
                <Alert tone="info" className="mb-4">
                  Waiting for approval by someone other than the buyer
                  {p.approval.requires_high_value_approval ? " with high-value approval rights (business owner or admin)" : ""}.
                </Alert>
              )}
              <Facts
                items={[
                  ["Total", <span key="t" className="tabular font-semibold">{formatINR(p.total_amount)}</span>],
                  ["Needed by", formatDate(p.expected_date)],
                  ["Created by", nameOf(p.created_by)],
                  ["Approval", p.approval.approved_at ? `${formatDateTime(p.approval.approved_at)} by ${nameOf(p.approval.approved_by)}` : "—"],
                  ["Ordered on", p.order_date ? `${formatDate(p.order_date)} by ${nameOf(p.ordered_by)}` : "—"],
                  ["Supplier", <Link key="s" href={`/suppliers/${p.supplier.id}`} className="text-indigo hover:underline">{p.supplier.code}</Link>],
                  ["Requisition", p.requisition_id ? <Link key="r" href={`/procurement/requisitions/${p.requisition_id}`} className="text-indigo hover:underline">View</Link> : "—"],
                  ["Approval comment", p.approval.comment ?? "—"],
                  ["Notes", p.notes ?? (p.cancel_reason ? `Cancelled: ${p.cancel_reason}` : "—")],
                ]}
              />
            </Panel>

            <Panel title="Lines" description="Quantities in each item's base unit.">
              <Table>
                <thead>
                  <tr>
                    <Th>#</Th>
                    <Th>Item</Th>
                    <Th className="text-right">Ordered</Th>
                    <Th className="text-right">Accepted</Th>
                    <Th className="text-right">Rejected</Th>
                    <Th className="text-right">Cancelled</Th>
                    <Th className="text-right">Open</Th>
                    <Th className="text-right">Price</Th>
                    <Th className="text-right">Amount</Th>
                    <Th>Expected</Th>
                  </tr>
                </thead>
                <tbody>
                  {p.lines.map((l) => (
                    <tr key={l.id}>
                      <Td className="tabular text-ink-muted">{l.line_no}</Td>
                      <Td>
                        <Link href={`/inventory/items/${l.item.id}`} className="font-medium text-indigo hover:underline">
                          {l.item.sku}
                        </Link>
                        <p className="text-xs text-ink-muted">{l.item.name}</p>
                      </Td>
                      <Td className="tabular text-right">{formatQty(l.qty_ordered, l.item.uom)}</Td>
                      <Td className="tabular text-right">{formatQty(l.qty_accepted)}</Td>
                      <Td className="tabular text-right">{Number(l.qty_rejected) ? formatQty(l.qty_rejected) : "—"}</Td>
                      <Td className="tabular text-right">{Number(l.qty_cancelled) ? formatQty(l.qty_cancelled) : "—"}</Td>
                      <Td className="tabular text-right font-medium">{formatQty(l.qty_open)}</Td>
                      <Td className="tabular text-right">{formatINR(l.unit_price)}</Td>
                      <Td className="tabular text-right">{formatINR(l.line_amount)}</Td>
                      <Td className="whitespace-nowrap">
                        <span className="tabular">{formatDate(l.expected_date)}</span>
                        {l.promised_date && l.promised_date !== l.expected_date && (
                          <p className="text-xs text-ink-muted">promised {formatDate(l.promised_date)}</p>
                        )}
                        {can("revise_dates") && Number(l.qty_open) > 0 && (
                          <Button size="sm" variant="link" className="block text-xs" onClick={() => setRedating(l)}>
                            Change
                          </Button>
                        )}
                      </Td>
                    </tr>
                  ))}
                </tbody>
              </Table>
            </Panel>

            <div className="grid items-start gap-6 lg:grid-cols-2">
              <Panel title="Goods receipts">
                <QueryState query={receipts} what="Receipts" isEmpty={(d) => d.items.length === 0} empty="Nothing received yet." skeleton="h-20">
                  {(data) => (
                    <ul className="divide-y divide-line">
                      {data.items.map((g) => (
                        <li key={g.id} className="py-3 text-sm">
                          <p>
                            <span className="font-medium">{g.grn_number}</span> · {formatDate(g.receipt_date)}
                            {g.delivery_note_ref && <span className="text-ink-muted"> · {g.delivery_note_ref}</span>} <SourceBadge source={g.data_source} />
                          </p>
                          <ul className="mt-1 text-ink-muted">
                            {g.lines.map((gl) => (
                              <li key={gl.id}>
                                {gl.item.sku}: {formatQty(gl.qty_accepted, gl.item.uom)} accepted into {gl.warehouse.code}
                                {Number(gl.qty_rejected) > 0 && `, ${formatQty(gl.qty_rejected)} rejected (${gl.rejection_reason})`}
                              </li>
                            ))}
                          </ul>
                        </li>
                      ))}
                    </ul>
                  )}
                </QueryState>
              </Panel>
              <Panel title="History">
                <QueryState query={history} what="History" skeleton="h-20">
                  {(rows) => (
                    <ol className="grid gap-3 text-sm">
                      {rows.map((h, n) => (
                        <li key={n} className="flex gap-3">
                          <span className="tabular w-36 shrink-0 text-ink-muted">{formatDateTime(h.created_at)}</span>
                          <span>
                            <span className="font-medium">{PO_STATUS_LABELS[h.to_status]}</span>
                            <span className="text-ink-muted"> by {h.changed_by ? nameOf(h.changed_by) : "the system"}</span>
                            {h.comment && <span className="text-ink-muted"> · {h.comment}</span>}
                          </span>
                        </li>
                      ))}
                    </ol>
                  )}
                </QueryState>
              </Panel>
            </div>

            {action && (
              <ActionDialog
                open
                onOpenChange={(v) => !v && setAction(null)}
                title={ACTION_COPY[action].title}
                description={ACTION_COPY[action].description}
                confirmLabel={ACTION_COPY[action].confirm}
                comment={ACTION_COPY[action].comment}
                commentLabel={action === "approve" || action === "mark-ordered" ? "Comment" : "Reason"}
                danger={ACTION_COPY[action].danger}
                onConfirm={transition(p, action)}
              />
            )}
            {receiving && <ReceiveDialog po={p} onOpenChange={setReceiving} />}
            {redating && <DateDialog po={p} line={redating} onOpenChange={(v) => !v && setRedating(null)} />}
          </div>
        );
      }}
    </QueryState>
  );
}
