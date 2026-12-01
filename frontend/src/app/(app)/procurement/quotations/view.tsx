"use client";

import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, Trash2 } from "lucide-react";
import { useState } from "react";

import { QuotationStatusBadge, SourceBadge } from "@/components/domain/badges";
import { ItemSelect, SupplierSelect } from "@/components/domain/pickers";
import { QueryState } from "@/components/domain/states";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Alert, Badge, Panel } from "@/components/ui/feedback";
import { Field, Input, Select } from "@/components/ui/form";
import { Pagination, Table, Td, Th } from "@/components/ui/table";
import { api } from "@/lib/api/client";
import type { ConversionOut, Page, QuotationOut, QuoteComparison } from "@/lib/api/types";
import { addDaysISO, formatQty, isValidQty, todayISO } from "@/lib/format";
import { hasPermission, useSession } from "@/lib/session";
import { formatDate, formatINR } from "@/lib/utils";

interface Line {
  key: number;
  itemId: string;
  quantity: string;
  uomId: string;
  price: string;
  lead: string;
}
let nextKey = 1;
const blankLine = (): Line => ({ key: nextKey++, itemId: "", quantity: "", uomId: "", price: "", lead: "" });

function UnitSelect({ itemId, value, onChange }: { itemId: string; value: string; onChange: (v: string) => void }) {
  const conversions = useQuery({
    queryKey: ["item", itemId, "conversions"],
    queryFn: () => api<ConversionOut[]>(`/items/${itemId}/uom-conversions`),
    enabled: Boolean(itemId),
  });
  return (
    <Select aria-label="Quoted unit" value={value} onChange={(e) => onChange(e.target.value)} disabled={!conversions.data?.length}>
      <option value="">Base unit</option>
      {conversions.data?.map((c) => (
        <option key={c.uom_id} value={c.uom_id}>
          {c.uom_code} (×{Number(c.factor_to_base)})
        </option>
      ))}
    </Select>
  );
}

function RecordQuotationDialog({ onOpenChange }: { onOpenChange: (v: boolean) => void }) {
  const queryClient = useQueryClient();
  const [supplier, setSupplier] = useState("");
  const [reference, setReference] = useState("");
  const [quoteDate, setQuoteDate] = useState(todayISO());
  const [validUntil, setValidUntil] = useState(addDaysISO(todayISO(), 30));
  const [lines, setLines] = useState<Line[]>([blankLine()]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const update = (key: number, patch: Partial<Line>) => setLines((ls) => ls.map((l) => (l.key === key ? { ...l, ...patch } : l)));

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!supplier) return setError("Choose the supplier who quoted.");
    const filled = lines.filter((l) => l.itemId || l.quantity || l.price);
    if (filled.length === 0) return setError("Add at least one quoted item.");
    if (filled.some((l) => !l.itemId || !isValidQty(l.quantity) || !isValidQty(l.price, { allowZero: true }) || (l.lead && !/^\d{1,3}$/.test(l.lead))))
      return setError("Each line needs an item, a quantity, a price and (optionally) a lead time in days.");
    setBusy(true);
    setError(null);
    try {
      await api("/procurement/quotations", {
        method: "POST",
        body: {
          supplier_id: supplier,
          supplier_reference: reference.trim() || null,
          quote_date: quoteDate,
          valid_until: validUntil,
          lines: filled.map((l) => ({
            item_id: l.itemId,
            quantity: l.quantity,
            uom_id: l.uomId || null,
            unit_price: l.price,
            lead_time_days: l.lead ? Number(l.lead) : null,
          })),
        },
      });
      await queryClient.invalidateQueries({ queryKey: ["quotations"] });
      onOpenChange(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "The quotation couldn't be recorded.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent
        title="Record a quotation"
        description="Enter prices as quoted, in the supplier's unit; StockMind converts them to the base unit for comparison."
        className="max-h-[92vh] w-[min(96vw,56rem)] overflow-y-auto"
      >
        <form onSubmit={submit} className="grid gap-4" noValidate>
          {error && <Alert tone="danger">{error}</Alert>}
          <div className="grid gap-4 sm:grid-cols-4">
            <Field id="qt-sup" label="Supplier" className="sm:col-span-2">
              <SupplierSelect value={supplier} onChange={setSupplier} />
            </Field>
            <Field id="qt-date" label="Quote date">
              <Input type="date" value={quoteDate} max={todayISO()} onChange={(e) => setQuoteDate(e.target.value)} />
            </Field>
            <Field id="qt-valid" label="Valid until">
              <Input type="date" value={validUntil} onChange={(e) => setValidUntil(e.target.value)} />
            </Field>
          </div>
          <Field id="qt-ref" label="Supplier's reference (optional)">
            <Input value={reference} onChange={(e) => setReference(e.target.value)} />
          </Field>
          {lines.map((l) => (
            <div key={l.key} className="grid gap-2 rounded-md border border-line p-3 sm:grid-cols-[minmax(0,2fr)_6rem_8rem_7rem_5rem_auto]">
              <ItemSelect aria-label="Item" value={l.itemId} onChange={(v) => update(l.key, { itemId: v, uomId: "" })} />
              <Input aria-label="Quantity" placeholder="Qty" inputMode="decimal" value={l.quantity} onChange={(e) => update(l.key, { quantity: e.target.value })} />
              <UnitSelect itemId={l.itemId} value={l.uomId} onChange={(v) => update(l.key, { uomId: v })} />
              <Input aria-label="Price per quoted unit" placeholder="₹ / unit" inputMode="decimal" value={l.price} onChange={(e) => update(l.key, { price: e.target.value })} />
              <Input aria-label="Lead time in days" placeholder="Days" inputMode="numeric" value={l.lead} onChange={(e) => update(l.key, { lead: e.target.value })} />
              <Button type="button" variant="ghost" aria-label="Remove line" disabled={lines.length === 1} onClick={() => setLines((ls) => ls.filter((x) => x.key !== l.key))}>
                <Trash2 aria-hidden />
              </Button>
            </div>
          ))}
          <div className="flex flex-wrap justify-between gap-3">
            <Button type="button" size="sm" variant="secondary" onClick={() => setLines((ls) => [...ls, blankLine()])}>
              <Plus aria-hidden /> Line
            </Button>
            <div className="flex gap-3">
              <Button type="button" variant="secondary" onClick={() => onOpenChange(false)}>
                Cancel
              </Button>
              <Button type="submit" loading={busy}>
                Record quotation
              </Button>
            </div>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function DecideDialog({ quote, accept, onOpenChange }: { quote: QuotationOut; accept: boolean; onOpenChange: (v: boolean) => void }) {
  const queryClient = useQueryClient();
  const [updateCatalogue, setUpdateCatalogue] = useState(false);
  const [comment, setComment] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api(`/procurement/quotations/${quote.id}/${accept ? "accept" : "reject"}`, {
        method: "POST",
        body: accept ? { version: quote.version, update_catalogue: updateCatalogue } : { version: quote.version, comment: comment.trim() || null },
      });
      await queryClient.invalidateQueries({ queryKey: ["quotations"] });
      await queryClient.invalidateQueries({ queryKey: ["supplier"] });
      onOpenChange(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "That didn't work.");
    } finally {
      setBusy(false);
    }
  }
  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent title={`${accept ? "Accept" : "Reject"} ${quote.number}?`} description={accept ? "The quoted prices are added to each item's price history." : undefined}>
        <form onSubmit={submit} className="grid gap-4" noValidate>
          {error && <Alert tone="danger">{error}</Alert>}
          {accept ? (
            <label className="flex items-start gap-2 text-sm">
              <input type="checkbox" className="mt-1" checked={updateCatalogue} onChange={(e) => setUpdateCatalogue(e.target.checked)} />
              Also set {quote.supplier.code}&apos;s catalogue price, lead time and MOQ from this quote (used as the default on new POs)
            </label>
          ) : (
            <Field id="qt-reject" label="Reason (optional)">
              <Input value={comment} onChange={(e) => setComment(e.target.value)} />
            </Field>
          )}
          <div className="flex justify-end gap-3">
            <Button type="button" variant="secondary" onClick={() => onOpenChange(false)}>
              Back
            </Button>
            <Button type="submit" variant={accept ? "primary" : "danger"} loading={busy}>
              {accept ? "Accept quotation" : "Reject quotation"}
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function Comparison({ itemId }: { itemId: string }) {
  const cmp = useQuery({
    queryKey: ["quotations", "compare", itemId],
    queryFn: () => api<QuoteComparison>(`/procurement/quotations/compare?item_id=${itemId}`),
  });
  return (
    <QueryState query={cmp} what="The comparison" isEmpty={(d) => d.rows.length === 0} empty="No quotation includes this item yet.">
      {(c) => (
        <div className="grid gap-3">
          <Table>
            <thead>
              <tr>
                <Th>Rank</Th>
                <Th>Supplier</Th>
                <Th>Quote</Th>
                <Th className="text-right">Price / {c.item.uom}</Th>
                <Th className="text-right">vs best</Th>
                <Th className="text-right">Quantity</Th>
                <Th className="text-right">Lead time</Th>
                <Th>Valid until</Th>
              </tr>
            </thead>
            <tbody>
              {c.rows.map((r) => (
                <tr key={r.quotation_id} className={r.is_best ? "bg-leaf-soft/50" : undefined}>
                  <Td className="tabular">{r.rank ?? "—"}</Td>
                  <Td>
                    {r.supplier.name} {r.is_best && <Badge tone="success">Best valid price</Badge>}
                  </Td>
                  <Td>
                    {r.number} <QuotationStatusBadge status={r.status} expired={r.is_expired} />
                  </Td>
                  <Td className="tabular text-right font-medium">{formatINR(r.unit_price_base)}</Td>
                  <Td className="tabular text-right">
                    {r.difference_vs_best_pct === null || r.is_best ? "—" : `${Number(r.difference_vs_best_pct) > 0 ? "+" : ""}${r.difference_vs_best_pct} %`}
                  </Td>
                  <Td className="tabular text-right">{formatQty(r.quantity_base, c.item.uom)}</Td>
                  <Td className="tabular text-right">{r.lead_time_days === null ? "—" : `${r.lead_time_days} d`}</Td>
                  <Td className="tabular">{formatDate(r.valid_until)}</Td>
                </tr>
              ))}
            </tbody>
          </Table>
          <ul className="list-disc pl-5 text-sm text-ink-muted">
            {c.notes.map((n) => (
              <li key={n}>{n}</li>
            ))}
          </ul>
        </div>
      )}
    </QueryState>
  );
}

export function QuotationsView() {
  const { data: me } = useSession();
  const canWrite = hasPermission(me, "quotations.write");
  const [page, setPage] = useState(1);
  const [compareItem, setCompareItem] = useState("");
  const [recording, setRecording] = useState(false);
  const [deciding, setDeciding] = useState<{ quote: QuotationOut; accept: boolean } | null>(null);
  const quotes = useQuery({
    queryKey: ["quotations", page],
    queryFn: () => api<Page<QuotationOut>>(`/procurement/quotations?page=${page}&page_size=20`),
    placeholderData: keepPreviousData,
  });

  return (
    <div className="grid gap-6">
      <Panel title="Compare quotations" description="Pick an item to rank the latest quotes for it by price per base unit. Expired and rejected quotes are shown but not ranked.">
        <div className="mb-4 max-w-md">
          <ItemSelect aria-label="Item to compare" value={compareItem} onChange={setCompareItem} placeholder="Choose an item" />
        </div>
        {compareItem ? <Comparison itemId={compareItem} /> : <p className="text-sm text-ink-muted">No item chosen.</p>}
      </Panel>
      <Panel
        title="Quotations"
        actions={
          canWrite && (
            <Button onClick={() => setRecording(true)}>
              <Plus aria-hidden /> Record quotation
            </Button>
          )
        }
      >
        <QueryState query={quotes} what="Quotations" isEmpty={(d) => d.items.length === 0} empty="No quotations recorded yet.">
          {(data) => (
            <>
              <Table>
                <thead>
                  <tr>
                    <Th>Quote</Th>
                    <Th>Supplier</Th>
                    <Th>Items</Th>
                    <Th>Dated</Th>
                    <Th>Valid until</Th>
                    <Th className="text-right">Total</Th>
                    <Th>Status</Th>
                    {canWrite && <Th />}
                  </tr>
                </thead>
                <tbody>
                  {data.items.map((q) => (
                    <tr key={q.id}>
                      <Td>
                        <span className="font-medium">{q.number}</span> <SourceBadge source={q.data_source} />
                        {q.supplier_reference && <p className="text-xs text-ink-muted">{q.supplier_reference}</p>}
                      </Td>
                      <Td>{q.supplier.name}</Td>
                      <Td className="text-sm">
                        {q.lines.map((l) => (
                          <p key={l.line_no}>
                            {l.item.sku}: {formatQty(l.quantity, l.uom.code)} at {formatINR(l.unit_price)}/{l.uom.code}
                            {l.uom.code !== l.item.uom && <span className="text-ink-muted"> = {formatINR(l.unit_price_base)}/{l.item.uom}</span>}
                          </p>
                        ))}
                      </Td>
                      <Td className="tabular">{formatDate(q.quote_date)}</Td>
                      <Td className="tabular">{formatDate(q.valid_until)}</Td>
                      <Td className="tabular text-right">{formatINR(q.total_amount)}</Td>
                      <Td>
                        <QuotationStatusBadge status={q.status} expired={q.is_expired} />
                      </Td>
                      {canWrite && (
                        <Td className="whitespace-nowrap text-right">
                          {q.status === "received" && !q.is_expired && (
                            <Button size="sm" variant="ghost" onClick={() => setDeciding({ quote: q, accept: true })}>
                              Accept
                            </Button>
                          )}
                          {q.status === "received" && (
                            <Button size="sm" variant="ghost" onClick={() => setDeciding({ quote: q, accept: false })}>
                              Reject
                            </Button>
                          )}
                        </Td>
                      )}
                    </tr>
                  ))}
                </tbody>
              </Table>
              <Pagination page={data.page} pages={data.pages} total={data.total} onPage={setPage} noun="quotation" />
            </>
          )}
        </QueryState>
      </Panel>
      {recording && <RecordQuotationDialog onOpenChange={setRecording} />}
      {deciding && <DecideDialog quote={deciding.quote} accept={deciding.accept} onOpenChange={(v) => !v && setDeciding(null)} />}
    </div>
  );
}
