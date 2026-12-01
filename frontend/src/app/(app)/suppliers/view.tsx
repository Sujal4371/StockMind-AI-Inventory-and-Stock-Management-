"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Plus } from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import { SourceBadge } from "@/components/domain/badges";
import { ItemSelect } from "@/components/domain/pickers";
import { QueryState } from "@/components/domain/states";
import { PageHeader } from "@/components/page-header";
import { Button } from "@/components/ui/button";
import { Badge, Panel } from "@/components/ui/feedback";
import { Input } from "@/components/ui/form";
import { Pagination, Table, Td, Th } from "@/components/ui/table";
import { api } from "@/lib/api/client";
import type { Page, SupplierOut } from "@/lib/api/types";
import { hasPermission, useSession } from "@/lib/session";

import { SupplierDialog } from "./supplier-form";

export function SuppliersView() {
  const { data: me } = useSession();
  const canWrite = hasPermission(me, "suppliers.write");
  const [page, setPage] = useState(1);
  const [q, setQ] = useState("");
  const [item, setItem] = useState("");
  const [inactive, setInactive] = useState(false);
  const [creating, setCreating] = useState(false);
  const params = new URLSearchParams({ page: String(page), page_size: "25" });
  if (q) params.set("q", q);
  if (item) params.set("item_id", item);
  if (inactive) params.set("include_inactive", "true");
  const suppliers = useQuery({
    queryKey: ["suppliers", params.toString()],
    queryFn: () => api<Page<SupplierOut>>(`/suppliers?${params}`),
    placeholderData: keepPreviousData,
  });

  return (
    <>
      <PageHeader title="Suppliers" description="Who supplies what, at what price, and how reliably they deliver." />
      <Panel
        title="Supplier register"
        actions={
          canWrite && (
            <Button onClick={() => setCreating(true)}>
              <Plus aria-hidden /> Register supplier
            </Button>
          )
        }
      >
        <div className="mb-4 grid gap-3 sm:grid-cols-3">
          <Input
            type="search"
            placeholder="Search code, name or GSTIN"
            aria-label="Search suppliers"
            value={q}
            onChange={(e) => {
              setQ(e.target.value);
              setPage(1);
            }}
          />
          <ItemSelect
            aria-label="Sells item"
            value={item}
            placeholder="Selling any item"
            onChange={(v) => {
              setItem(v);
              setPage(1);
            }}
          />
          <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" checked={inactive} onChange={(e) => setInactive(e.target.checked)} /> Include inactive
          </label>
        </div>
        <QueryState
          query={suppliers}
          what="Suppliers"
          isEmpty={(d) => d.items.length === 0}
          empty={q || item ? "No suppliers match." : "No suppliers registered yet."}
        >
          {(data) => (
            <>
              <Table>
                <thead>
                  <tr>
                    <Th>Code</Th>
                    <Th>Name</Th>
                    <Th>GSTIN</Th>
                    <Th className="text-right">Items</Th>
                    <Th className="text-right">Lead time</Th>
                    <Th className="text-right">Terms</Th>
                    <Th>Status</Th>
                  </tr>
                </thead>
                <tbody>
                  {data.items.map((s) => (
                    <tr key={s.id}>
                      <Td>
                        <Link href={`/suppliers/${s.id}`} className="font-medium text-indigo hover:underline">
                          {s.code}
                        </Link>
                      </Td>
                      <Td>
                        <span className="mr-2">{s.name}</span>
                        <SourceBadge source={s.data_source} />
                      </Td>
                      <Td className="tabular text-ink-muted">{s.gstin ?? "—"}</Td>
                      <Td className="tabular text-right">{s.item_count}</Td>
                      <Td className="tabular text-right">{s.default_lead_time_days} d</Td>
                      <Td className="tabular text-right">{s.payment_terms_days} d</Td>
                      <Td>{s.is_active ? <Badge tone="success">Active</Badge> : <Badge>Inactive</Badge>}</Td>
                    </tr>
                  ))}
                </tbody>
              </Table>
              <Pagination page={data.page} pages={data.pages} total={data.total} onPage={setPage} noun="supplier" />
            </>
          )}
        </QueryState>
      </Panel>
      {creating && <SupplierDialog onOpenChange={setCreating} />}
    </>
  );
}
