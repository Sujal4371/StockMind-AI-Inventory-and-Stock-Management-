"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Pencil, Plus } from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useState } from "react";

import { SourceBadge } from "@/components/domain/badges";
import { ItemSelect } from "@/components/domain/pickers";
import { Facts, Kpi, QueryState } from "@/components/domain/states";
import { PageHeader } from "@/components/page-header";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Alert, Badge, Panel } from "@/components/ui/feedback";
import { Field, Input } from "@/components/ui/form";
import { Table, Td, Th } from "@/components/ui/table";
import { api } from "@/lib/api/client";
import type { SupplierItemOut, SupplierOut, SupplierPerformance } from "@/lib/api/types";
import { formatDays, formatQty, formatShare, isValidQty, todayISO } from "@/lib/format";
import { hasPermission, useSession } from "@/lib/session";
import { formatDate, formatINR } from "@/lib/utils";

import { SupplierDialog } from "../supplier-form";

function CatalogueDialog({
  supplier,
  entry,
  onOpenChange,
}: {
  supplier: SupplierOut;
  entry?: SupplierItemOut;
  onOpenChange: (v: boolean) => void;
}) {
  const queryClient = useQueryClient();
  const [itemId, setItemId] = useState(entry?.item.id ?? "");
  const [price, setPrice] = useState(entry?.unit_price ?? "");
  const [moq, setMoq] = useState(entry?.moq_base ?? "0");
  const [multiple, setMultiple] = useState(entry?.order_multiple_base ?? "1");
  const [lead, setLead] = useState(String(entry?.lead_time_days ?? supplier.default_lead_time_days));
  const [capacity, setCapacity] = useState(entry?.capacity_per_week_base ?? "");
  const [preferred, setPreferred] = useState(entry?.is_preferred ?? false);
  const [validFrom, setValidFrom] = useState(entry?.valid_from ?? todayISO());
  const [validTo, setValidTo] = useState(entry?.valid_to ?? "");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!itemId) return setError("Choose an item.");
    if (!isValidQty(price, { allowZero: true })) return setError("Enter the price per base unit in INR.");
    if (!isValidQty(moq, { allowZero: true }) || !isValidQty(multiple)) return setError("MOQ and order multiple must be numbers (multiple above zero).");
    if (!/^\d{1,3}$/.test(lead)) return setError("Lead time is a whole number of days.");
    if (capacity && !isValidQty(capacity)) return setError("Weekly capacity must be above zero, or empty.");
    setBusy(true);
    setError(null);
    try {
      await api(`/suppliers/${supplier.id}/items/${itemId}`, {
        method: "PUT",
        body: {
          version: entry?.version,
          unit_price: price,
          moq_base: moq,
          order_multiple_base: multiple,
          lead_time_days: Number(lead),
          capacity_per_week_base: capacity || null,
          is_preferred: preferred,
          valid_from: validFrom || null,
          valid_to: validTo || null,
        },
      });
      await queryClient.invalidateQueries({ queryKey: ["supplier", supplier.id] });
      await queryClient.invalidateQueries({ queryKey: ["item", itemId] });
      onOpenChange(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "The catalogue entry couldn't be saved.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent
        title={entry ? `${entry.item.sku} from ${supplier.code}` : `Add an item ${supplier.code} supplies`}
        description="Quantities and prices are per the item's base unit. A price change is kept in the item's price history."
        className="max-h-[92vh] w-[min(96vw,38rem)] overflow-y-auto"
      >
        <form onSubmit={submit} className="grid gap-4" noValidate>
          {error && <Alert tone="danger">{error}</Alert>}
          <Field id="cat-item" label="Item">
            <ItemSelect value={itemId} onChange={setItemId} disabled={Boolean(entry)} types={["raw_material", "packaging", "consumable", "semi_finished"]} />
          </Field>
          <div className="grid gap-4 sm:grid-cols-3">
            <Field id="cat-price" label="Price (₹ / base unit)">
              <Input inputMode="decimal" value={price} onChange={(e) => setPrice(e.target.value)} />
            </Field>
            <Field id="cat-moq" label="Minimum order">
              <Input inputMode="decimal" value={moq} onChange={(e) => setMoq(e.target.value)} />
            </Field>
            <Field id="cat-mult" label="Order multiple">
              <Input inputMode="decimal" value={multiple} onChange={(e) => setMultiple(e.target.value)} />
            </Field>
            <Field id="cat-lead" label="Lead time (days)">
              <Input inputMode="numeric" value={lead} onChange={(e) => setLead(e.target.value)} />
            </Field>
            <Field id="cat-cap" label="Capacity / week">
              <Input inputMode="decimal" value={capacity} placeholder="No limit" onChange={(e) => setCapacity(e.target.value)} />
            </Field>
          </div>
          <div className="grid gap-4 sm:grid-cols-2">
            <Field id="cat-from" label="Valid from">
              <Input type="date" value={validFrom} onChange={(e) => setValidFrom(e.target.value)} />
            </Field>
            <Field id="cat-to" label="Valid until (optional)">
              <Input type="date" value={validTo} onChange={(e) => setValidTo(e.target.value)} />
            </Field>
          </div>
          <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" checked={preferred} onChange={(e) => setPreferred(e.target.checked)} />
            Preferred supplier for this item (replaces any other preferred supplier)
          </label>
          <div className="flex justify-end gap-3">
            <Button type="button" variant="secondary" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" loading={busy}>
              Save
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function PerformancePanel({ supplierId }: { supplierId: string }) {
  const perf = useQuery({
    queryKey: ["supplier", supplierId, "performance"],
    queryFn: () => api<SupplierPerformance>(`/suppliers/${supplierId}/performance`),
  });
  return (
    <Panel title="Delivery reliability" description="Measured from goods receipts against the date promised when each PO was placed.">
      <QueryState query={perf} what="Delivery reliability" skeleton="h-24">
        {(p) => (
          <div className="grid gap-4">
            {!p.sufficient_data && (
              <Alert tone="warning" title="Not enough history yet">
                {p.deliveries} deliver{p.deliveries === 1 ? "y" : "ies"} in the last two years; at least {p.min_deliveries} are needed before
                these figures mean much.
              </Alert>
            )}
            <div className="grid gap-3 sm:grid-cols-3 lg:grid-cols-6">
              <Kpi label="Deliveries" value={p.deliveries} hint="Last 2 years" />
              <Kpi label="On time" value={formatShare(p.on_time_rate)} />
              <Kpi label="Median lateness" value={formatDays(p.median_lateness_days)} />
              <Kpi label="90th percentile" value={formatDays(p.p90_lateness_days)} hint="9 in 10 arrive within" />
              <Kpi label="Fill rate" value={formatShare(p.fill_rate)} hint="Accepted ÷ ordered, closed lines" />
              <Kpi label="Rejected" value={formatShare(p.rejected_share)} hint="Of quantity received" />
            </div>
            <p className="text-xs text-ink-muted">
              {p.open_lines} PO line{p.open_lines === 1 ? "" : "s"} still open. {p.notes.join(" ")}
            </p>
          </div>
        )}
      </QueryState>
    </Panel>
  );
}

export function SupplierDetailView() {
  const { id } = useParams<{ id: string }>();
  const { data: me } = useSession();
  const queryClient = useQueryClient();
  const canWrite = hasPermission(me, "suppliers.write");
  const [editing, setEditing] = useState(false);
  const [entry, setEntry] = useState<SupplierItemOut | "new" | null>(null);

  const supplier = useQuery({ queryKey: ["supplier", id], queryFn: () => api<SupplierOut>(`/suppliers/${id}`) });
  const catalogue = useQuery({
    queryKey: ["supplier", id, "items"],
    queryFn: () => api<SupplierItemOut[]>(`/suppliers/${id}/items`),
  });
  const toggle = useMutation({
    mutationFn: (s: SupplierOut) => api(`/suppliers/${s.id}`, { method: "PATCH", body: { version: s.version, is_active: !s.is_active } }),
    onSettled: () => queryClient.invalidateQueries({ queryKey: ["supplier", id] }),
  });
  const remove = useMutation({
    mutationFn: (e: SupplierItemOut) => api(`/suppliers/${id}/items/${e.item.id}`, { method: "DELETE" }),
    onSettled: () => queryClient.invalidateQueries({ queryKey: ["supplier", id] }),
  });

  return (
    <QueryState query={supplier} what="This supplier">
      {(s) => (
        <>
          <PageHeader
            title={s.name}
            description={`${s.code}${s.gstin ? ` · GSTIN ${s.gstin}` : ""}`}
            actions={
              canWrite && (
                <div className="flex gap-2">
                  <Button variant="secondary" loading={toggle.isPending} onClick={() => toggle.mutate(s)}>
                    {s.is_active ? "Deactivate" : "Reactivate"}
                  </Button>
                  <Button variant="secondary" onClick={() => setEditing(true)}>
                    <Pencil aria-hidden /> Edit
                  </Button>
                </div>
              )
            }
          />
          <div className="grid gap-6">
            <Panel>
              <div className="mb-4 flex flex-wrap gap-2">
                {s.is_active ? <Badge tone="success">Active</Badge> : <Badge>Inactive: no new purchase orders</Badge>}
                <SourceBadge source={s.data_source} />
              </div>
              <Facts
                items={[
                  ["Contact", s.contact_name ?? "—"],
                  ["Email", s.email ?? "—"],
                  ["Phone", s.phone ?? "—"],
                  ["Address", s.address ?? "—"],
                  ["Payment terms", `${s.payment_terms_days} days`],
                  ["Usual lead time", `${s.default_lead_time_days} days`],
                  ["Items supplied", s.item_count],
                  ["Notes", s.notes ?? "—"],
                ]}
              />
              {toggle.error && <p className="mt-3 text-sm text-madder">{toggle.error.message}</p>}
            </Panel>

            <PerformancePanel supplierId={s.id} />

            <Panel
              title="Catalogue"
              description="What this supplier sells you and on what terms."
              actions={
                canWrite && (
                  <Button size="sm" onClick={() => setEntry("new")}>
                    <Plus aria-hidden /> Add item
                  </Button>
                )
              }
            >
              <QueryState query={catalogue} what="The catalogue" isEmpty={(d) => d.length === 0} empty="No items listed yet.">
                {(rows) => (
                  <Table>
                    <thead>
                      <tr>
                        <Th>Item</Th>
                        <Th className="text-right">Price</Th>
                        <Th className="text-right">MOQ</Th>
                        <Th className="text-right">Multiple</Th>
                        <Th className="text-right">Lead time</Th>
                        <Th>Valid</Th>
                        {canWrite && <Th />}
                      </tr>
                    </thead>
                    <tbody>
                      {rows.map((r) => (
                        <tr key={r.item.id}>
                          <Td>
                            <Link href={`/inventory/items/${r.item.id}`} className="font-medium text-indigo hover:underline">
                              {r.item.sku}
                            </Link>
                            {r.is_preferred && <Badge tone="indigo" className="ml-2">Preferred</Badge>}
                            <p className="text-ink-muted">{r.item.name}</p>
                          </Td>
                          <Td className="tabular text-right">
                            {formatINR(r.unit_price)} <span className="text-ink-muted">/ {r.item.uom}</span>
                          </Td>
                          <Td className="tabular text-right">{formatQty(r.moq_base)}</Td>
                          <Td className="tabular text-right">{formatQty(r.order_multiple_base)}</Td>
                          <Td className="tabular text-right">{r.lead_time_days} d</Td>
                          <Td className="tabular text-ink-muted">
                            {formatDate(r.valid_from)}
                            {r.valid_to ? ` – ${formatDate(r.valid_to)}` : " onwards"}
                          </Td>
                          {canWrite && (
                            <Td className="whitespace-nowrap text-right">
                              <Button size="sm" variant="ghost" onClick={() => setEntry(r)}>
                                Edit
                              </Button>
                              <Button size="sm" variant="ghost" onClick={() => remove.mutate(r)}>
                                Remove
                              </Button>
                            </Td>
                          )}
                        </tr>
                      ))}
                    </tbody>
                  </Table>
                )}
              </QueryState>
            </Panel>
          </div>
          {editing && <SupplierDialog supplier={s} onOpenChange={setEditing} />}
          {entry && <CatalogueDialog supplier={s} entry={entry === "new" ? undefined : entry} onOpenChange={(v) => !v && setEntry(null)} />}
        </>
      )}
    </QueryState>
  );
}
