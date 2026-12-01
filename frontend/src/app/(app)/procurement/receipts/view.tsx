"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useState } from "react";

import { SourceBadge } from "@/components/domain/badges";
import { SupplierSelect } from "@/components/domain/pickers";
import { QueryState } from "@/components/domain/states";
import { Panel } from "@/components/ui/feedback";
import { Input } from "@/components/ui/form";
import { Pagination, Table, Td, Th } from "@/components/ui/table";
import { api } from "@/lib/api/client";
import type { Page, ReceiptOut } from "@/lib/api/types";
import { formatQty } from "@/lib/format";
import { usePeople } from "@/lib/people";
import { formatDate } from "@/lib/utils";

export function ReceiptsView() {
  const [page, setPage] = useState(1);
  const nameOf = usePeople();
  const [supplier, setSupplier] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const params = new URLSearchParams({ page: String(page), page_size: "25" });
  if (supplier) params.set("supplier_id", supplier);
  if (from) params.set("from", from);
  if (to) params.set("to", to);
  const receipts = useQuery({
    queryKey: ["receipts", params.toString()],
    queryFn: () => api<Page<ReceiptOut>>(`/procurement/receipts?${params}`),
    placeholderData: keepPreviousData,
  });

  return (
    <Panel title="Goods receipts" description="Each receipt adds the accepted quantity to stock at the PO price. Post a receipt from the purchase order.">
      <div className="mb-4 grid gap-3 sm:grid-cols-3">
        <SupplierSelect aria-label="Supplier" value={supplier} onChange={(v) => { setSupplier(v); setPage(1); }} placeholder="All suppliers" />
        <Input type="date" aria-label="From" value={from} onChange={(e) => { setFrom(e.target.value); setPage(1); }} />
        <Input type="date" aria-label="To" value={to} onChange={(e) => { setTo(e.target.value); setPage(1); }} />
      </div>
      <QueryState query={receipts} what="Receipts" isEmpty={(d) => d.items.length === 0} empty="No goods receipts match.">
        {(data) => (
          <>
            <Table>
              <thead>
                <tr>
                  <Th>Receipt</Th>
                  <Th>Date</Th>
                  <Th>PO</Th>
                  <Th>Supplier</Th>
                  <Th>Lines</Th>
                  <Th>Received by</Th>
                </tr>
              </thead>
              <tbody>
                {data.items.map((g) => (
                  <tr key={g.id}>
                    <Td>
                      <span className="font-medium">{g.grn_number}</span> <SourceBadge source={g.data_source} />
                      {g.delivery_note_ref && <p className="text-xs text-ink-muted">{g.delivery_note_ref}</p>}
                    </Td>
                    <Td className="tabular">{formatDate(g.receipt_date)}</Td>
                    <Td>
                      <Link href={`/procurement/purchase-orders/${g.po_id}`} className="text-indigo hover:underline">
                        {g.po_number}
                      </Link>
                    </Td>
                    <Td>{g.supplier.name}</Td>
                    <Td className="text-sm">
                      {g.lines.map((l) => (
                        <p key={l.id}>
                          {l.item.sku}: {formatQty(l.qty_accepted, l.item.uom)} accepted → {l.warehouse.code}
                          {Number(l.qty_rejected) > 0 && <span className="text-madder">, {formatQty(l.qty_rejected)} rejected</span>}
                        </p>
                      ))}
                    </Td>
                    <Td className="text-sm text-ink-muted">{nameOf(g.received_by)}</Td>
                  </tr>
                ))}
              </tbody>
            </Table>
            <Pagination page={data.page} pages={data.pages} total={data.total} onPage={setPage} noun="receipt" />
          </>
        )}
      </QueryState>
    </Panel>
  );
}
