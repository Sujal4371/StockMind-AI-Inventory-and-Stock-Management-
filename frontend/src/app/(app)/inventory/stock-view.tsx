"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { ArrowRightLeft, Download } from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import { BalanceStatusBadge } from "@/components/domain/badges";
import { MovementDialog, useCanMoveStock } from "@/components/domain/movement-dialog";
import { WarehouseSelect } from "@/components/domain/pickers";
import { Kpi, QueryState } from "@/components/domain/states";
import { Button } from "@/components/ui/button";
import { Panel, Skeleton } from "@/components/ui/feedback";
import { Input, Select } from "@/components/ui/form";
import { Pagination, Table, Td, Th } from "@/components/ui/table";
import { api } from "@/lib/api/client";
import {
  BALANCE_STATUS_LABELS,
  ITEM_TYPE_LABELS,
  type BalanceOut,
  type BalanceStatus,
  type InventoryDashboard,
  type ItemType,
  type Page,
} from "@/lib/api/types";
import { formatQty } from "@/lib/format";
import { formatINR } from "@/lib/utils";

export function StockView() {
  const canMove = useCanMoveStock();
  const [page, setPage] = useState(1);
  const [q, setQ] = useState("");
  const [warehouse, setWarehouse] = useState("");
  const [status, setStatus] = useState<BalanceStatus | "">("");
  const [itemType, setItemType] = useState<ItemType | "">("");
  const [move, setMove] = useState<{ itemId?: string; warehouseId?: string } | null>(null);

  const dashboard = useQuery({
    queryKey: ["inventory-dashboard"],
    queryFn: () => api<InventoryDashboard>("/inventory/dashboard"),
  });
  const params = new URLSearchParams({ page: String(page), page_size: "25" });
  if (q) params.set("q", q);
  if (warehouse) params.set("warehouse_id", warehouse);
  if (status) params.set("status", status);
  if (itemType) params.set("item_type", itemType);
  const balances = useQuery({
    queryKey: ["balances", params.toString()],
    queryFn: () => api<Page<BalanceOut>>(`/inventory/balances?${params}`),
    placeholderData: keepPreviousData,
  });
  const reset = <T,>(set: (v: T) => void) => (v: T) => {
    set(v);
    setPage(1);
  };

  return (
    <div className="grid gap-6">
      {dashboard.isPending ? (
        <Skeleton className="h-20 w-full" />
      ) : dashboard.data ? (
        <div className="grid grid-cols-2 gap-3 lg:grid-cols-5">
          <Kpi label="Stock value (standard cost)" value={formatINR(dashboard.data.stock_value, 0)} />
          <Kpi label="Active SKUs" value={dashboard.data.sku_count} hint={`${dashboard.data.warehouse_count} warehouses`} />
          <Kpi label="Low" value={dashboard.data.low_stock_count} tone={dashboard.data.low_stock_count ? "warning" : undefined} hint="At or below reorder level" />
          <Kpi label="Below safety stock" value={dashboard.data.below_safety_count} tone={dashboard.data.below_safety_count ? "danger" : undefined} />
          <Kpi label="Out of stock" value={dashboard.data.out_of_stock_count} tone={dashboard.data.out_of_stock_count ? "danger" : undefined} hint="Nothing available" />
        </div>
      ) : null}

      <Panel
        title="Stock balances"
        description="On hand, reserved for released production orders, and available, per warehouse. Quantities are in each item's base unit."
        actions={
          <div className="flex gap-2">
            <Button variant="secondary" asChild>
              <a href="/api/v1/inventory/balances/export.csv">
                <Download aria-hidden /> CSV
              </a>
            </Button>
            {canMove && (
              <Button onClick={() => setMove({})}>
                <ArrowRightLeft aria-hidden /> Record movement
              </Button>
            )}
          </div>
        }
      >
        <div className="mb-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <Input
            type="search"
            placeholder="Search SKU or name"
            aria-label="Search stock"
            value={q}
            onChange={(e) => reset(setQ)(e.target.value)}
          />
          <WarehouseSelect aria-label="Warehouse" value={warehouse} onChange={reset(setWarehouse)} placeholder="All warehouses" />
          <Select aria-label="Status" value={status} onChange={(e) => reset(setStatus)(e.target.value as BalanceStatus | "")}>
            <option value="">Any status</option>
            {(Object.keys(BALANCE_STATUS_LABELS) as BalanceStatus[]).map((s) => (
              <option key={s} value={s}>
                {BALANCE_STATUS_LABELS[s]}
              </option>
            ))}
          </Select>
          <Select aria-label="Item type" value={itemType} onChange={(e) => reset(setItemType)(e.target.value as ItemType | "")}>
            <option value="">All item types</option>
            {(Object.keys(ITEM_TYPE_LABELS) as ItemType[]).map((t) => (
              <option key={t} value={t}>
                {ITEM_TYPE_LABELS[t]}
              </option>
            ))}
          </Select>
        </div>
        <QueryState
          query={balances}
          what="Stock balances"
          isEmpty={(d) => d.items.length === 0}
          empty={q || warehouse || status || itemType ? "Nothing matches these filters." : "No stock has been recorded yet. Post an opening balance or receive goods to get started."}
        >
          {(data) => (
            <>
              <Table>
                <thead>
                  <tr>
                    <Th>Item</Th>
                    <Th>Warehouse</Th>
                    <Th className="text-right">On hand</Th>
                    <Th className="text-right">Reserved</Th>
                    <Th className="text-right">Available</Th>
                    <Th className="text-right">Reorder level</Th>
                    <Th>Status</Th>
                    <Th className="text-right">Value</Th>
                    {canMove && (
                      <Th>
                        <span className="sr-only">Actions</span>
                      </Th>
                    )}
                  </tr>
                </thead>
                <tbody>
                  {data.items.map((b) => (
                    <tr key={`${b.item.id}:${b.warehouse.id}`}>
                      <Td>
                        <Link href={`/inventory/items/${b.item.id}`} className="font-medium text-indigo hover:underline">
                          {b.item.sku}
                        </Link>
                        <p className="text-ink-muted">{b.item.name}</p>
                      </Td>
                      <Td>{b.warehouse.code}</Td>
                      <Td className="tabular text-right">{formatQty(b.on_hand, b.item.uom)}</Td>
                      <Td className="tabular text-right text-ink-muted">{formatQty(b.reserved)}</Td>
                      <Td className="tabular text-right font-medium">{formatQty(b.available)}</Td>
                      <Td className="tabular text-right text-ink-muted">{formatQty(b.reorder_level)}</Td>
                      <Td>
                        <BalanceStatusBadge status={b.status} />
                      </Td>
                      <Td className="tabular text-right">{formatINR(b.value, 0)}</Td>
                      {canMove && (
                        <Td className="text-right">
                          <Button size="sm" variant="ghost" onClick={() => setMove({ itemId: b.item.id, warehouseId: b.warehouse.id })}>
                            Move
                          </Button>
                        </Td>
                      )}
                    </tr>
                  ))}
                </tbody>
              </Table>
              <Pagination page={data.page} pages={data.pages} total={data.total} onPage={setPage} noun="balance" />
            </>
          )}
        </QueryState>
      </Panel>
      {move && (
        <MovementDialog open onOpenChange={(v) => !v && setMove(null)} itemId={move.itemId} warehouseId={move.warehouseId} />
      )}
    </div>
  );
}
