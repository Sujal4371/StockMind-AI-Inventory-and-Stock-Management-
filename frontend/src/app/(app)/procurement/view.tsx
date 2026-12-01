"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Plus } from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import { POStatusBadge, SourceBadge } from "@/components/domain/badges";
import { SupplierSelect } from "@/components/domain/pickers";
import { QueryState } from "@/components/domain/states";
import { Button } from "@/components/ui/button";
import { Badge, Panel } from "@/components/ui/feedback";
import { Input, Select } from "@/components/ui/form";
import { Pagination, Table, Td, Th } from "@/components/ui/table";
import { api } from "@/lib/api/client";
import { PO_STATUS_LABELS, type Page, type POStatus, type POSummary } from "@/lib/api/types";
import { hasPermission, useSession } from "@/lib/session";
import { formatDate, formatINR } from "@/lib/utils";

const QUICK: { label: string; statuses: POStatus[] }[] = [
  { label: "Open", statuses: ["draft", "pending_approval", "approved", "ordered", "partially_received"] },
  { label: "Awaiting approval", statuses: ["pending_approval"] },
  { label: "Expected in", statuses: ["ordered", "partially_received"] },
  { label: "All", statuses: [] },
];

export function PurchaseOrdersView() {
  const { data: me } = useSession();
  const canCreate = hasPermission(me, "po.create");
  const [page, setPage] = useState(1);
  const [quick, setQuick] = useState(0);
  const [status, setStatus] = useState<POStatus | "">("");
  const [supplier, setSupplier] = useState("");
  const [q, setQ] = useState("");
  const [overdue, setOverdue] = useState(false);

  const params = new URLSearchParams({ page: String(page), page_size: "25" });
  const statuses = status ? [status] : QUICK[quick]!.statuses;
  statuses.forEach((s) => params.append("status", s));
  if (supplier) params.set("supplier_id", supplier);
  if (q) params.set("q", q);
  if (overdue) params.set("overdue", "true");
  const pos = useQuery({
    queryKey: ["purchase-orders", params.toString()],
    queryFn: () => api<Page<POSummary>>(`/procurement/purchase-orders?${params}`),
    placeholderData: keepPreviousData,
  });

  return (
    <Panel
      title="Purchase orders"
      actions={
        canCreate && (
          <Button asChild>
            <Link href="/procurement/purchase-orders/new">
              <Plus aria-hidden /> New purchase order
            </Link>
          </Button>
        )
      }
    >
      <div className="mb-3 flex flex-wrap gap-2" role="group" aria-label="Quick filters">
        {QUICK.map((f, n) => (
          <Button
            key={f.label}
            size="sm"
            variant={n === quick && !status ? "primary" : "secondary"}
            onClick={() => {
              setQuick(n);
              setStatus("");
              setPage(1);
            }}
          >
            {f.label}
          </Button>
        ))}
      </div>
      <div className="mb-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <Input type="search" placeholder="PO number" aria-label="Search PO number" value={q} onChange={(e) => { setQ(e.target.value); setPage(1); }} />
        <SupplierSelect aria-label="Supplier" value={supplier} onChange={(v) => { setSupplier(v); setPage(1); }} placeholder="All suppliers" />
        <Select aria-label="Status" value={status} onChange={(e) => { setStatus(e.target.value as POStatus | ""); setPage(1); }}>
          <option value="">Status: {QUICK[quick]!.label.toLowerCase()}</option>
          {(Object.keys(PO_STATUS_LABELS) as POStatus[]).map((s) => (
            <option key={s} value={s}>
              {PO_STATUS_LABELS[s]}
            </option>
          ))}
        </Select>
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={overdue} onChange={(e) => { setOverdue(e.target.checked); setPage(1); }} /> Only overdue
        </label>
      </div>
      <QueryState query={pos} what="Purchase orders" isEmpty={(d) => d.items.length === 0} empty="No purchase orders match.">
        {(data) => (
          <>
            <Table>
              <thead>
                <tr>
                  <Th>PO</Th>
                  <Th>Supplier</Th>
                  <Th>Status</Th>
                  <Th>Ordered</Th>
                  <Th>Expected</Th>
                  <Th className="text-right">Lines</Th>
                  <Th className="text-right">Total</Th>
                </tr>
              </thead>
              <tbody>
                {data.items.map((p) => (
                  <tr key={p.id}>
                    <Td>
                      <Link href={`/procurement/purchase-orders/${p.id}`} className="font-medium text-indigo hover:underline">
                        {p.po_number}
                      </Link>{" "}
                      <SourceBadge source={p.data_source} />
                    </Td>
                    <Td>{p.supplier.name}</Td>
                    <Td>
                      <div className="flex flex-wrap gap-1.5">
                        <POStatusBadge status={p.status} />
                        {p.is_overdue && <Badge tone="danger">Overdue</Badge>}
                      </div>
                    </Td>
                    <Td className="tabular text-ink-muted">{formatDate(p.order_date)}</Td>
                    <Td className="tabular">{formatDate(p.expected_date)}</Td>
                    <Td className="tabular text-right">{p.line_count}</Td>
                    <Td className="tabular text-right">{formatINR(p.total_amount)}</Td>
                  </tr>
                ))}
              </tbody>
            </Table>
            <Pagination page={data.page} pages={data.pages} total={data.total} onPage={setPage} noun="purchase order" />
          </>
        )}
      </QueryState>
    </Panel>
  );
}
