"use client";

import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowRightLeft, Download } from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import { ActionDialog } from "@/components/domain/action-dialog";
import { SourceBadge } from "@/components/domain/badges";
import { invalidateStock, MovementDialog, useCanMoveStock } from "@/components/domain/movement-dialog";
import { ItemSelect, WarehouseSelect } from "@/components/domain/pickers";
import { QueryState } from "@/components/domain/states";
import { Button } from "@/components/ui/button";
import { Badge, Panel } from "@/components/ui/feedback";
import { Input, Select } from "@/components/ui/form";
import { Pagination, Table, Td, Th } from "@/components/ui/table";
import { api, newIdempotencyKey } from "@/lib/api/client";
import { REASON_LABELS, TXN_LABELS, type Page, type TransactionOut, type TxnType } from "@/lib/api/types";
import { formatQty } from "@/lib/format";
import { usePeople } from "@/lib/people";
import { hasPermission, useSession } from "@/lib/session";
import { cn, formatDateTime } from "@/lib/utils";

const NOT_REVERSIBLE: TxnType[] = ["purchase_receipt", "production_consumption", "production_output"];

const REFERENCE_LABELS: Record<string, string> = {
  goods_receipt: "Goods receipt",
  production_order: "Production order",
  sales: "Sales",
  other: "Other",
};

export function MovementsView() {
  const { data: me } = useSession();
  const nameOf = usePeople();
  const queryClient = useQueryClient();
  const canMove = useCanMoveStock();
  const canReverse = hasPermission(me, "stock.adjust");
  const [page, setPage] = useState(1);
  const [item, setItem] = useState("");
  const [warehouse, setWarehouse] = useState("");
  const [type, setType] = useState<TxnType | "">("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [recording, setRecording] = useState(false);
  const [reversing, setReversing] = useState<TransactionOut | null>(null);

  const filters = new URLSearchParams();
  if (item) filters.set("item_id", item);
  if (warehouse) filters.set("warehouse_id", warehouse);
  if (type) filters.set("txn_type", type);
  if (from) filters.set("occurred_from", `${from}T00:00:00+05:30`);
  if (to) filters.set("occurred_to", `${to}T23:59:59+05:30`);
  const params = new URLSearchParams(filters);
  params.set("page", String(page));
  params.set("page_size", "25");
  const txns = useQuery({
    queryKey: ["transactions", params.toString()],
    queryFn: () => api<Page<TransactionOut>>(`/inventory/transactions?${params}`),
    placeholderData: keepPreviousData,
  });
  const reset = <T,>(set: (v: T) => void) => (v: T) => {
    set(v);
    setPage(1);
  };

  return (
    <Panel
      title="Movement ledger"
      description="Every change to stock, newest first. Entries are never edited or deleted; corrections are posted as reversing entries."
      actions={
        <div className="flex gap-2">
          <Button variant="secondary" asChild>
            <a href={`/api/v1/inventory/transactions/export.csv?${filters}`}>
              <Download aria-hidden /> CSV
            </a>
          </Button>
          {canMove && (
            <Button onClick={() => setRecording(true)}>
              <ArrowRightLeft aria-hidden /> Record movement
            </Button>
          )}
        </div>
      }
    >
      <div className="mb-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
        <ItemSelect aria-label="Item" value={item} onChange={reset(setItem)} placeholder="All items" />
        <WarehouseSelect aria-label="Warehouse" value={warehouse} onChange={reset(setWarehouse)} placeholder="All warehouses" />
        <Select aria-label="Movement type" value={type} onChange={(e) => reset(setType)(e.target.value as TxnType | "")}>
          <option value="">All movement types</option>
          {(Object.keys(TXN_LABELS) as TxnType[]).map((t) => (
            <option key={t} value={t}>
              {TXN_LABELS[t]}
            </option>
          ))}
        </Select>
        <Input type="date" aria-label="From date" value={from} onChange={(e) => reset(setFrom)(e.target.value)} />
        <Input type="date" aria-label="To date" value={to} onChange={(e) => reset(setTo)(e.target.value)} />
      </div>
      <QueryState query={txns} what="Movements" isEmpty={(d) => d.items.length === 0} empty="No movements match these filters.">
        {(data) => (
          <>
            <Table>
              <thead>
                <tr>
                  <Th>When / by</Th>
                  <Th>Movement</Th>
                  <Th>Item</Th>
                  <Th>Warehouse</Th>
                  <Th className="text-right">Quantity</Th>
                  <Th className="text-right">Balance after</Th>
                  <Th>Reference</Th>
                  <Th>
                    <span className="sr-only">Actions</span>
                  </Th>
                </tr>
              </thead>
              <tbody>
                {data.items.map((t) => {
                  const reversible =
                    canReverse && !NOT_REVERSIBLE.includes(t.txn_type) && !t.reversal_of_id && !t.reversed_by_id;
                  return (
                    <tr key={t.id}>
                      <Td className="whitespace-nowrap text-ink-muted">
                        <span className="tabular">{formatDateTime(t.occurred_at)}</span>
                        <p className="text-xs">{nameOf(t.created_by)}</p>
                      </Td>
                      <Td>
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span>{TXN_LABELS[t.txn_type]}</span>
                          {t.reason_code && <Badge tone="neutral">{REASON_LABELS[t.reason_code]}</Badge>}
                          {t.reversed_by_id && <Badge tone="neutral">Reversed</Badge>}
                          <SourceBadge source={t.data_source} />
                        </div>
                        {t.notes && <p className="max-w-64 truncate text-xs text-ink-muted" title={t.notes}>{t.notes}</p>}
                      </Td>
                      <Td>
                        <Link href={`/inventory/items/${t.item.id}`} className="font-medium text-indigo hover:underline">
                          {t.item.sku}
                        </Link>
                      </Td>
                      <Td>{t.warehouse.code}</Td>
                      <Td className={cn("tabular text-right font-medium", t.direction > 0 ? "text-leaf" : "text-madder")}>
                        {t.direction > 0 ? "+" : "−"}
                        {formatQty(t.quantity, t.item.uom)}
                      </Td>
                      <Td className="tabular text-right">{formatQty(t.balance_after)}</Td>
                      <Td className="text-ink-muted">
                        {t.reference_type === "production_order" && t.reference_id ? (
                          <Link href={`/production/orders/${t.reference_id}`} className="text-indigo hover:underline">
                            Production order
                          </Link>
                        ) : (
                          (t.reference_type && (REFERENCE_LABELS[t.reference_type] ?? t.reference_type)) || "—"
                        )}
                      </Td>
                      <Td className="text-right">
                        {reversible && (
                          <Button size="sm" variant="ghost" onClick={() => setReversing(t)}>
                            Reverse
                          </Button>
                        )}
                      </Td>
                    </tr>
                  );
                })}
              </tbody>
            </Table>
            <Pagination page={data.page} pages={data.pages} total={data.total} onPage={setPage} noun="movement" />
          </>
        )}
      </QueryState>
      {recording && <MovementDialog open onOpenChange={setRecording} />}
      {reversing && (
        <ActionDialog
          open
          onOpenChange={(v) => !v && setReversing(null)}
          title="Reverse this movement?"
          description={`Posts an opposite entry for ${formatQty(reversing.quantity, reversing.item.uom)} of ${reversing.item.sku}${reversing.transfer_group_id ? " in both warehouses" : ""}. The original stays in the ledger.`}
          confirmLabel="Post reversal"
          comment="optional"
          commentLabel="Note"
          onConfirm={async (notes) => {
            await api(`/inventory/transactions/${reversing.id}/reverse`, {
              method: "POST",
              body: { notes },
              idempotencyKey: newIdempotencyKey(),
            });
            invalidateStock(queryClient);
          }}
        />
      )}
    </Panel>
  );
}
