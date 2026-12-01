"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowRightLeft, Pencil, Plus, Trash2 } from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useState } from "react";

import { BalanceStatusBadge, SourceBadge } from "@/components/domain/badges";
import { invalidateStock, MovementDialog, useCanMoveStock } from "@/components/domain/movement-dialog";
import { useUoms, WarehouseSelect } from "@/components/domain/pickers";
import { Facts, QueryState } from "@/components/domain/states";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Alert, Badge, Panel } from "@/components/ui/feedback";
import { Field, Input, Select } from "@/components/ui/form";
import { Table, Td, Th } from "@/components/ui/table";
import { api } from "@/lib/api/client";
import {
  ITEM_TYPE_LABELS,
  TXN_LABELS,
  type ItemDetail,
  type Page,
  type PolicyOut,
  type PriceHistoryOut,
  type TransactionOut,
} from "@/lib/api/types";
import { formatQty, isValidQty } from "@/lib/format";
import { hasPermission, useSession } from "@/lib/session";
import { cn, formatDate, formatDateTime, formatINR } from "@/lib/utils";

import { useCategories } from "../view";

function EditItemDialog({ item, onOpenChange }: { item: ItemDetail; onOpenChange: (v: boolean) => void }) {
  const queryClient = useQueryClient();
  const categories = useCategories();
  const [name, setName] = useState(item.name);
  const [cost, setCost] = useState(item.standard_cost);
  const [category, setCategory] = useState(item.category_id ?? "");
  const [active, setActive] = useState(item.is_active);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!isValidQty(cost, { allowZero: true })) return setError("Standard cost must be a price in INR.");
    setBusy(true);
    setError(null);
    try {
      await api(`/items/${item.id}`, {
        method: "PATCH",
        body: { version: item.version, name, standard_cost: cost, category_id: category || null, is_active: active },
      });
      await queryClient.invalidateQueries({ queryKey: ["item", item.id] });
      await queryClient.invalidateQueries({ queryKey: ["items"] });
      onOpenChange(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "The item couldn't be saved.");
    } finally {
      setBusy(false);
    }
  }
  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent title={`Edit ${item.sku}`}>
        <form onSubmit={submit} className="grid gap-4" noValidate>
          {error && <Alert tone="danger">{error}</Alert>}
          <Field id="edit-name" label="Name">
            <Input value={name} onChange={(e) => setName(e.target.value)} />
          </Field>
          <Field id="edit-cost" label="Standard cost (₹ per base unit)" hint="Used to value stock.">
            <Input inputMode="decimal" value={cost} onChange={(e) => setCost(e.target.value)} />
          </Field>
          <Field id="edit-category" label="Category">
            <Select value={category} onChange={(e) => setCategory(e.target.value)}>
              <option value="">No category</option>
              {categories.data?.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.path}
                </option>
              ))}
            </Select>
          </Field>
          <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" checked={active} onChange={(e) => setActive(e.target.checked)} />
            Active (inactive items can&apos;t receive new stock)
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

function PolicyDialog({
  itemId,
  uom,
  policy,
  onOpenChange,
}: {
  itemId: string;
  uom: string;
  policy?: PolicyOut;
  onOpenChange: (v: boolean) => void;
}) {
  const queryClient = useQueryClient();
  const [warehouse, setWarehouse] = useState(policy?.warehouse.id ?? "");
  const [reorder, setReorder] = useState(policy?.reorder_level ?? "0");
  const [safety, setSafety] = useState(policy?.safety_stock ?? "0");
  const [max, setMax] = useState(policy?.max_stock ?? "");
  const [reorderQty, setReorderQty] = useState(policy?.reorder_qty ?? "");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!warehouse) return setError("Choose a warehouse.");
    for (const [label, v, optional] of [
      ["Reorder level", reorder, false],
      ["Safety stock", safety, false],
      ["Maximum stock", max, true],
      ["Reorder quantity", reorderQty, true],
    ] as const) {
      if (!(optional && !v) && !isValidQty(v, { allowZero: label !== "Reorder quantity" }))
        return setError(`${label} must be a number with up to 4 decimals.`);
    }
    setBusy(true);
    setError(null);
    try {
      await api("/inventory/policies", {
        method: "PUT",
        body: {
          item_id: itemId,
          warehouse_id: warehouse,
          reorder_level: reorder,
          safety_stock: safety,
          max_stock: max || null,
          reorder_qty: reorderQty || null,
        },
      });
      invalidateStock(queryClient);
      onOpenChange(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "The policy couldn't be saved.");
    } finally {
      setBusy(false);
    }
  }
  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent
        title="Stock policy"
        description={`Levels in ${uom}. Low-stock alerts fire when available stock reaches the reorder level; below-safety alerts when on-hand stock drops under safety stock.`}
      >
        <form onSubmit={submit} className="grid gap-4" noValidate>
          {error && <Alert tone="danger">{error}</Alert>}
          <Field id="pol-wh" label="Warehouse">
            <WarehouseSelect value={warehouse} onChange={setWarehouse} disabled={Boolean(policy)} />
          </Field>
          <div className="grid gap-4 sm:grid-cols-2">
            <Field id="pol-reorder" label="Reorder level">
              <Input inputMode="decimal" value={reorder} onChange={(e) => setReorder(e.target.value)} />
            </Field>
            <Field id="pol-safety" label="Safety stock">
              <Input inputMode="decimal" value={safety} onChange={(e) => setSafety(e.target.value)} />
            </Field>
            <Field id="pol-max" label="Maximum stock (optional)">
              <Input inputMode="decimal" value={max} onChange={(e) => setMax(e.target.value)} />
            </Field>
            <Field id="pol-qty" label="Reorder quantity (optional)">
              <Input inputMode="decimal" value={reorderQty} onChange={(e) => setReorderQty(e.target.value)} />
            </Field>
          </div>
          <div className="flex justify-end gap-3">
            <Button type="button" variant="secondary" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" loading={busy}>
              Save policy
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function ConversionDialog({ item, onOpenChange }: { item: ItemDetail; onOpenChange: (v: boolean) => void }) {
  const queryClient = useQueryClient();
  const uoms = useUoms();
  const [uom, setUom] = useState("");
  const [factor, setFactor] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!uom) return setError("Choose a unit.");
    if (!/^\d+(\.\d{1,6})?$/.test(factor) || Number(factor) <= 0) return setError("Enter how many base units one of these holds.");
    setBusy(true);
    setError(null);
    try {
      await api(`/items/${item.id}/uom-conversions`, { method: "PUT", body: { uom_id: uom, factor_to_base: factor } });
      await queryClient.invalidateQueries({ queryKey: ["item", item.id] });
      onOpenChange(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "The conversion couldn't be saved.");
    } finally {
      setBusy(false);
    }
  }
  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent title="Add a unit" description={`For example: 1 bag = 50 ${item.base_uom.code}.`}>
        <form onSubmit={submit} className="grid gap-4" noValidate>
          {error && <Alert tone="danger">{error}</Alert>}
          <div className="grid gap-4 sm:grid-cols-2">
            <Field id="conv-uom" label="Unit">
              <Select value={uom} onChange={(e) => setUom(e.target.value)}>
                <option value="">Choose a unit</option>
                {uoms.data
                  ?.filter((u) => u.id !== item.base_uom.id)
                  .map((u) => (
                    <option key={u.id} value={u.id}>
                      {u.code} — {u.name}
                    </option>
                  ))}
              </Select>
            </Field>
            <Field id="conv-factor" label={`${item.base_uom.code} in one`}>
              <Input inputMode="decimal" value={factor} onChange={(e) => setFactor(e.target.value)} />
            </Field>
          </div>
          <div className="flex justify-end gap-3">
            <Button type="button" variant="secondary" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" loading={busy}>
              Add unit
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

export function ItemDetailView() {
  const { id } = useParams<{ id: string }>();
  const { data: me } = useSession();
  const queryClient = useQueryClient();
  const canWrite = hasPermission(me, "items.write");
  const canMove = useCanMoveStock();
  const canSeeSuppliers = hasPermission(me, "suppliers.read");
  const [editing, setEditing] = useState(false);
  const [moving, setMoving] = useState<string | null>(null);
  const [policy, setPolicy] = useState<PolicyOut | "new" | null>(null);
  const [addingUnit, setAddingUnit] = useState(false);

  const item = useQuery({ queryKey: ["item", id], queryFn: () => api<ItemDetail>(`/items/${id}`) });
  const movements = useQuery({
    queryKey: ["transactions", "item", id],
    queryFn: () => api<Page<TransactionOut>>(`/inventory/transactions?item_id=${id}&page_size=10`),
  });
  const prices = useQuery({
    queryKey: ["item", id, "prices"],
    queryFn: () => api<PriceHistoryOut[]>(`/items/${id}/price-history`),
    enabled: canSeeSuppliers,
  });

  return (
    <QueryState query={item} what="This item">
      {(it) => (
        <div className="grid gap-6">
          <Panel
            title={`${it.sku} — ${it.name}`}
            description={it.description ?? undefined}
            actions={
              <div className="flex flex-wrap gap-2">
                {canWrite && (
                  <Button variant="secondary" onClick={() => setEditing(true)}>
                    <Pencil aria-hidden /> Edit
                  </Button>
                )}
                {canMove && it.is_active && (
                  <Button onClick={() => setMoving("")}>
                    <ArrowRightLeft aria-hidden /> Record movement
                  </Button>
                )}
              </div>
            }
          >
            <div className="mb-4 flex flex-wrap gap-2">
              <Badge tone="indigo">{ITEM_TYPE_LABELS[it.item_type]}</Badge>
              {it.is_active ? <Badge tone="success">Active</Badge> : <Badge>Inactive</Badge>}
              <SourceBadge source={it.data_source} />
            </div>
            <Facts
              items={[
                ["Category", it.category_path ?? "—"],
                ["Base unit", it.base_uom.code],
                ["Standard cost", `${formatINR(it.standard_cost)} / ${it.base_uom.code}`],
                ["Last changed", formatDateTime(it.updated_at)],
              ]}
            />
          </Panel>

          <div className="grid items-start gap-6 lg:grid-cols-2">
            <Panel title="Stock by warehouse">
              {it.balances.length === 0 ? (
                <p className="text-ink-muted">No stock recorded yet.</p>
              ) : (
                <Table>
                  <thead>
                    <tr>
                      <Th>Warehouse</Th>
                      <Th className="text-right">On hand</Th>
                      <Th className="text-right">Reserved</Th>
                      <Th className="text-right">Available</Th>
                      <Th>Status</Th>
                      {canMove && <Th />}
                    </tr>
                  </thead>
                  <tbody>
                    {it.balances.map((b) => (
                      <tr key={b.warehouse.id}>
                        <Td>{b.warehouse.code}</Td>
                        <Td className="tabular text-right">{formatQty(b.on_hand, it.base_uom.code)}</Td>
                        <Td className="tabular text-right text-ink-muted">{formatQty(b.reserved)}</Td>
                        <Td className="tabular text-right font-medium">{formatQty(b.available)}</Td>
                        <Td>
                          <BalanceStatusBadge status={b.status} />
                        </Td>
                        {canMove && (
                          <Td className="text-right">
                            <Button size="sm" variant="ghost" onClick={() => setMoving(b.warehouse.id)}>
                              Move
                            </Button>
                          </Td>
                        )}
                      </tr>
                    ))}
                  </tbody>
                </Table>
              )}
            </Panel>

            <Panel
              title="Stock policies"
              actions={
                canWrite && (
                  <Button size="sm" variant="secondary" onClick={() => setPolicy("new")}>
                    <Plus aria-hidden /> Policy
                  </Button>
                )
              }
            >
              {it.policies.length === 0 ? (
                <p className="text-ink-muted">No reorder level or safety stock set, so no low-stock alerts.</p>
              ) : (
                <Table>
                  <thead>
                    <tr>
                      <Th>Warehouse</Th>
                      <Th className="text-right">Reorder level</Th>
                      <Th className="text-right">Safety</Th>
                      <Th className="text-right">Reorder qty</Th>
                      {canWrite && <Th />}
                    </tr>
                  </thead>
                  <tbody>
                    {it.policies.map((p) => (
                      <tr key={p.warehouse.id}>
                        <Td>{p.warehouse.code}</Td>
                        <Td className="tabular text-right">{formatQty(p.reorder_level)}</Td>
                        <Td className="tabular text-right">{formatQty(p.safety_stock)}</Td>
                        <Td className="tabular text-right">{formatQty(p.reorder_qty)}</Td>
                        {canWrite && (
                          <Td className="text-right">
                            <Button size="sm" variant="ghost" onClick={() => setPolicy(p)}>
                              Edit
                            </Button>
                          </Td>
                        )}
                      </tr>
                    ))}
                  </tbody>
                </Table>
              )}
            </Panel>

            <Panel
              title="Units"
              description={`Stock is counted in ${it.base_uom.code}. Other units are converted on entry.`}
              actions={
                canWrite && (
                  <Button size="sm" variant="secondary" onClick={() => setAddingUnit(true)}>
                    <Plus aria-hidden /> Unit
                  </Button>
                )
              }
            >
              {it.conversions.length === 0 ? (
                <p className="text-ink-muted">Only the base unit.</p>
              ) : (
                <ul className="divide-y divide-line">
                  {it.conversions.map((c) => (
                    <li key={c.uom_id} className="flex items-center justify-between py-2 text-sm">
                      <span className="tabular">
                        1 {c.uom_code} = {formatQty(c.factor_to_base, it.base_uom.code)}
                      </span>
                      {canWrite && (
                        <Button
                          size="sm"
                          variant="ghost"
                          aria-label={`Remove ${c.uom_code}`}
                          onClick={async () => {
                            await api(`/items/${it.id}/uom-conversions/${c.uom_id}`, { method: "DELETE" });
                            await queryClient.invalidateQueries({ queryKey: ["item", it.id] });
                          }}
                        >
                          <Trash2 aria-hidden />
                        </Button>
                      )}
                    </li>
                  ))}
                </ul>
              )}
            </Panel>

            {canSeeSuppliers && (
              <Panel title="Suppliers" description="Catalogue terms. Prices are per base unit.">
                {it.suppliers.length === 0 ? (
                  <p className="text-ink-muted">No supplier lists this item.</p>
                ) : (
                  <Table>
                    <thead>
                      <tr>
                        <Th>Supplier</Th>
                        <Th className="text-right">Price</Th>
                        <Th className="text-right">MOQ</Th>
                        <Th className="text-right">Lead time</Th>
                      </tr>
                    </thead>
                    <tbody>
                      {it.suppliers.map((s) => (
                        <tr key={s.supplier_id}>
                          <Td>
                            <Link href={`/suppliers/${s.supplier_id}`} className="font-medium text-indigo hover:underline">
                              {s.supplier_code}
                            </Link>
                            {s.is_preferred && <Badge tone="indigo" className="ml-2">Preferred</Badge>}
                          </Td>
                          <Td className="tabular text-right">{formatINR(s.unit_price)}</Td>
                          <Td className="tabular text-right">{formatQty(s.moq_base)}</Td>
                          <Td className="tabular text-right">{s.lead_time_days} d</Td>
                        </tr>
                      ))}
                    </tbody>
                  </Table>
                )}
                {prices.data && prices.data.length > 0 && (
                  <details className="mt-4 text-sm">
                    <summary className="cursor-pointer font-medium text-indigo">Price history ({prices.data.length})</summary>
                    <Table className="mt-2">
                      <thead>
                        <tr>
                          <Th>Date</Th>
                          <Th>Supplier</Th>
                          <Th>Source</Th>
                          <Th className="text-right">Price</Th>
                        </tr>
                      </thead>
                      <tbody>
                        {prices.data.slice(0, 30).map((p, n) => (
                          <tr key={n}>
                            <Td className="tabular">{formatDate(p.effective_date)}</Td>
                            <Td>{p.supplier.code}</Td>
                            <Td className="text-ink-muted">{p.source.replace("_", " ")}</Td>
                            <Td className="tabular text-right">{formatINR(p.unit_price)}</Td>
                          </tr>
                        ))}
                      </tbody>
                    </Table>
                  </details>
                )}
              </Panel>
            )}
          </div>

          <Panel title="Recent movements">
            <QueryState query={movements} what="Movements" isEmpty={(d) => d.items.length === 0} empty="No movements yet.">
              {(data) => (
                <Table>
                  <thead>
                    <tr>
                      <Th>When</Th>
                      <Th>Movement</Th>
                      <Th>Warehouse</Th>
                      <Th className="text-right">Quantity</Th>
                      <Th className="text-right">Balance after</Th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.items.map((t) => (
                      <tr key={t.id}>
                        <Td className="tabular text-ink-muted">{formatDateTime(t.occurred_at)}</Td>
                        <Td>
                          {TXN_LABELS[t.txn_type]} <SourceBadge source={t.data_source} />
                        </Td>
                        <Td>{t.warehouse.code}</Td>
                        <Td className={cn("tabular text-right", t.direction > 0 ? "text-leaf" : "text-madder")}>
                          {t.direction > 0 ? "+" : "−"}
                          {formatQty(t.quantity)}
                        </Td>
                        <Td className="tabular text-right">{formatQty(t.balance_after)}</Td>
                      </tr>
                    ))}
                  </tbody>
                </Table>
              )}
            </QueryState>
          </Panel>

          {editing && <EditItemDialog item={it} onOpenChange={setEditing} />}
          {moving !== null && (
            <MovementDialog open onOpenChange={(v) => !v && setMoving(null)} itemId={it.id} warehouseId={moving || undefined} />
          )}
          {policy && (
            <PolicyDialog
              itemId={it.id}
              uom={it.base_uom.code}
              policy={policy === "new" ? undefined : policy}
              onOpenChange={(v) => !v && setPolicy(null)}
            />
          )}
          {addingUnit && <ConversionDialog item={it} onOpenChange={setAddingUnit} />}
        </div>
      )}
    </QueryState>
  );
}
