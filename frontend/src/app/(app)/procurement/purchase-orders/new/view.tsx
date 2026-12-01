"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useMemo, useState } from "react";

import { SupplierSelect, useItems } from "@/components/domain/pickers";
import { Button } from "@/components/ui/button";
import { Alert, Panel } from "@/components/ui/feedback";
import { Field, Input, Select } from "@/components/ui/form";
import { Table, Td, Th } from "@/components/ui/table";
import { api, ApiError, newIdempotencyKey } from "@/lib/api/client";
import type { POOut, SupplierItemOut } from "@/lib/api/types";
import { addDaysISO, formatQty, isValidQty, todayISO } from "@/lib/format";
import { hasPermission, useSession } from "@/lib/session";
import { formatINR } from "@/lib/utils";

interface Line {
  key: number;
  itemId: string;
  quantity: string;
  price: string;
}

let nextKey = 1;
const newLine = (): Line => ({ key: nextKey++, itemId: "", quantity: "", price: "" });

export function NewPurchaseOrderView() {
  const router = useRouter();
  const queryClient = useQueryClient();
  const { data: me } = useSession();
  const items = useItems(["raw_material", "packaging", "consumable", "semi_finished"]);
  const [supplierId, setSupplierId] = useState("");
  const [expected, setExpected] = useState(addDaysISO(todayISO(), 7));
  const [notes, setNotes] = useState("");
  const [lines, setLines] = useState<Line[]>([newLine()]);
  const [error, setError] = useState<string | null>(null);
  const [lineErrors, setLineErrors] = useState<Record<number, string>>({});
  const [busy, setBusy] = useState(false);
  const idempotencyKey = useMemo(() => newIdempotencyKey(), []);

  const catalogue = useQuery({
    queryKey: ["supplier", supplierId, "items"],
    queryFn: () => api<SupplierItemOut[]>(`/suppliers/${supplierId}/items`),
    enabled: Boolean(supplierId),
  });
  const offers = new Map((catalogue.data ?? []).filter((o) => o.is_active).map((o) => [o.item.id, o]));
  const itemInfo = new Map((items.data?.items ?? []).map((i) => [i.id, i]));

  const update = (key: number, patch: Partial<Line>) =>
    setLines((ls) => ls.map((l) => (l.key === key ? { ...l, ...patch } : l)));

  const total = lines.reduce((sum, l) => {
    const price = l.price || offers.get(l.itemId)?.unit_price;
    return isValidQty(l.quantity) && price ? sum + Number(l.quantity) * Number(price) : sum;
  }, 0);

  if (!hasPermission(me, "po.create")) return <Alert tone="info">Your role can view purchase orders but not create them.</Alert>;

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    const errs: Record<number, string> = {};
    const filled = lines.filter((l) => l.itemId || l.quantity);
    filled.forEach((l) => {
      if (!l.itemId) errs[l.key] = "Choose an item.";
      else if (!isValidQty(l.quantity)) errs[l.key] = "Enter a quantity above zero.";
      else if (l.price && !isValidQty(l.price, { allowZero: true })) errs[l.key] = "Price must be in INR with up to 4 decimals.";
      else if (!l.price && !offers.has(l.itemId)) errs[l.key] = "No catalogue price: enter the agreed price.";
    });
    const ids = filled.map((l) => l.itemId);
    if (new Set(ids).size !== ids.length) setError("List each item once.");
    setLineErrors(errs);
    if (!supplierId) return setError("Choose a supplier.");
    if (filled.length === 0) return setError("Add at least one line.");
    if (Object.keys(errs).length || new Set(ids).size !== ids.length) return;
    setBusy(true);
    setError(null);
    try {
      const po = await api<POOut>("/procurement/purchase-orders", {
        method: "POST",
        idempotencyKey,
        body: {
          supplier_id: supplierId,
          expected_date: expected,
          notes: notes.trim() || null,
          lines: filled.map((l) => ({ item_id: l.itemId, quantity: l.quantity.trim(), unit_price: l.price.trim() || null })),
        },
      });
      await queryClient.invalidateQueries({ queryKey: ["purchase-orders"] });
      router.push(`/procurement/purchase-orders/${po.id}`);
    } catch (err) {
      setError(err instanceof ApiError || err instanceof Error ? err.message : "The purchase order couldn't be created.");
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} noValidate className="grid gap-6">
      <Panel title="New purchase order" description="Saved as a draft. It then needs submitting and approval by someone other than you before it can be sent.">
        <div className="grid gap-4 sm:grid-cols-[minmax(0,2fr)_12rem]">
          <Field id="po-supplier" label="Supplier">
            <SupplierSelect value={supplierId} onChange={setSupplierId} />
          </Field>
          <Field id="po-expected" label="Needed by">
            <Input type="date" value={expected} onChange={(e) => setExpected(e.target.value)} />
          </Field>
        </div>
        <Field id="po-notes" label="Notes (optional)" className="mt-4">
          <Input value={notes} maxLength={2000} onChange={(e) => setNotes(e.target.value)} />
        </Field>
      </Panel>

      <Panel
        title="Lines"
        description="Quantities and prices are per the item's base unit. Leave the price empty to use the supplier's catalogue price."
        actions={
          <Button type="button" size="sm" variant="secondary" onClick={() => setLines((ls) => [...ls, newLine()])}>
            <Plus aria-hidden /> Line
          </Button>
        }
      >
        {error && <Alert tone="danger" className="mb-4">{error}</Alert>}
        <Table>
          <thead>
            <tr>
              <Th className="w-1/2">Item</Th>
              <Th>Quantity</Th>
              <Th>Price (₹)</Th>
              <Th className="text-right">Amount</Th>
              <Th />
            </tr>
          </thead>
          <tbody>
            {lines.map((l) => {
              const offer = offers.get(l.itemId);
              const uom = itemInfo.get(l.itemId)?.base_uom.code;
              const price = l.price || offer?.unit_price;
              return (
                <tr key={l.key}>
                  <Td>
                    <Select aria-label="Item" value={l.itemId} onChange={(e) => update(l.key, { itemId: e.target.value })}>
                      <option value="">Choose an item</option>
                      {catalogue.data && catalogue.data.length > 0 && (
                        <optgroup label="From this supplier's catalogue">
                          {catalogue.data.map((o) => (
                            <option key={o.item.id} value={o.item.id}>
                              {o.item.sku} — {o.item.name}
                            </option>
                          ))}
                        </optgroup>
                      )}
                      <optgroup label="Other items (enter a price)">
                        {items.data?.items
                          .filter((i) => !offers.has(i.id))
                          .map((i) => (
                            <option key={i.id} value={i.id}>
                              {i.sku} — {i.name}
                            </option>
                          ))}
                      </optgroup>
                    </Select>
                    {offer && (
                      <p className="mt-1 text-xs text-ink-muted">
                        Catalogue: {formatINR(offer.unit_price)}/{uom} · MOQ {formatQty(offer.moq_base, uom)} · multiple{" "}
                        {formatQty(offer.order_multiple_base)} · {offer.lead_time_days} days
                      </p>
                    )}
                    {lineErrors[l.key] && <p className="mt-1 text-xs text-madder">{lineErrors[l.key]}</p>}
                  </Td>
                  <Td>
                    <div className="flex items-center gap-2">
                      <Input aria-label="Quantity" inputMode="decimal" className="w-28" value={l.quantity} onChange={(e) => update(l.key, { quantity: e.target.value })} />
                      <span className="text-ink-muted">{uom}</span>
                    </div>
                  </Td>
                  <Td>
                    <Input
                      aria-label="Unit price"
                      inputMode="decimal"
                      className="w-28"
                      placeholder={offer ? Number(offer.unit_price).toString() : "Required"}
                      value={l.price}
                      onChange={(e) => update(l.key, { price: e.target.value })}
                    />
                  </Td>
                  <Td className="tabular text-right">
                    {isValidQty(l.quantity) && price ? formatINR(Number(l.quantity) * Number(price)) : "—"}
                  </Td>
                  <Td className="text-right">
                    {lines.length > 1 && (
                      <Button type="button" size="sm" variant="ghost" aria-label="Remove line" onClick={() => setLines((ls) => ls.filter((x) => x.key !== l.key))}>
                        <Trash2 aria-hidden />
                      </Button>
                    )}
                  </Td>
                </tr>
              );
            })}
          </tbody>
        </Table>
        <div className="mt-4 flex flex-wrap items-center justify-between gap-3">
          <p className="tabular text-sm">
            Estimated total <span className="font-semibold">{formatINR(total)}</span>{" "}
            <span className="text-ink-muted">(the server recalculates it exactly)</span>
          </p>
          <div className="flex gap-3">
            <Button type="button" variant="secondary" asChild>
              <Link href="/procurement">Cancel</Link>
            </Button>
            <Button type="submit" loading={busy}>
              Save draft
            </Button>
          </div>
        </div>
      </Panel>
    </form>
  );
}
