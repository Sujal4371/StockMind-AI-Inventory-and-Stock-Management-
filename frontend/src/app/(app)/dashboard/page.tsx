"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";

import { ProductionStatusBadge, SourceBadge } from "@/components/domain/badges";
import { Kpi, QueryState } from "@/components/domain/states";
import { CURRENT_PHASE } from "@/components/navigation";
import { PageHeader } from "@/components/page-header";
import { Alert, Badge, Panel, Skeleton } from "@/components/ui/feedback";
import { Table, Td, Th } from "@/components/ui/table";
import { api } from "@/lib/api/client";
import {
  ALERT_RULE_LABELS,
  ROLE_LABELS,
  TXN_LABELS,
  type AlertOut,
  type InventoryDashboard,
  type Page,
  type POSummary,
  type ProductionOrderOut,
} from "@/lib/api/types";
import { formatQty } from "@/lib/format";
import { hasPermission, useSession } from "@/lib/session";
import { cn, formatDate, formatDateTime, formatINR } from "@/lib/utils";

const ROADMAP: { phase: number; name: string }[] = [
  { phase: 2, name: "Accounts, roles, policies and audit log" },
  { phase: 3, name: "Inventory, suppliers, purchasing and production data" },
  { phase: 4, name: "Demand forecasting" },
  { phase: 5, name: "Digital Twin simulator" },
  { phase: 6, name: "Purchase plan optimisation" },
  { phase: 7, name: "AI copilot" },
  { phase: 8, name: "AI purchasing assistants with approvals" },
  { phase: 9, name: "Production planning, analytics and probabilistic simulation" },
  { phase: 10, name: "Hardening, deployment and documentation" },
];

function Count({ href, label, value, tone }: { href: string; label: string; value: number | undefined; tone?: "danger" | "warning" }) {
  return (
    <Link href={href} className="flex items-center justify-between gap-3 rounded-md px-2 py-2 hover:bg-greige">
      <span>{label}</span>
      {value === undefined ? (
        <Skeleton className="h-5 w-8" />
      ) : (
        <span className={cn("tabular font-semibold", value > 0 && tone === "danger" && "text-madder", value > 0 && tone === "warning" && "text-turmeric")}>
          {value}
        </span>
      )}
    </Link>
  );
}

export default function DashboardPage() {
  const { data: me } = useSession();
  const canPO = hasPermission(me, "po.read");
  const canProd = hasPermission(me, "production.read");
  const dashboard = useQuery({ queryKey: ["inventory-dashboard"], queryFn: () => api<InventoryDashboard>("/inventory/dashboard") });
  const alerts = useQuery({ queryKey: ["alerts", "dashboard"], queryFn: () => api<Page<AlertOut>>("/alerts?page_size=6") });
  const pending = useQuery({
    queryKey: ["purchase-orders", "pending"],
    queryFn: () => api<Page<POSummary>>("/procurement/purchase-orders?status=pending_approval&page_size=5"),
    enabled: canPO,
  });
  const overdue = useQuery({
    queryKey: ["purchase-orders", "overdue"],
    queryFn: () => api<Page<POSummary>>("/procurement/purchase-orders?overdue=true&page_size=5"),
    enabled: canPO,
  });
  const running = useQuery({
    queryKey: ["production-orders", "running"],
    queryFn: () => api<Page<ProductionOrderOut>>("/production/orders?status=released&status=in_progress&page_size=6"),
    enabled: canProd,
  });
  if (!me) return null;
  const firstName = me.user.full_name.split(" ")[0];
  const d = dashboard.data;

  return (
    <>
      <PageHeader title={`Welcome, ${firstName}`} description={`${me.organization.name}, signed in as ${ROLE_LABELS[me.user.role]}`} />
      {me.organization.is_demo && (
        <Alert tone="warning" title="Demo organisation" className="mb-6">
          Everything here is synthetic: generated suppliers, prices and three years of simulated plant history. No real company, order or person is involved.
        </Alert>
      )}

      <div className="mb-6 grid grid-cols-2 gap-3 lg:grid-cols-4">
        {d ? (
          <>
            <Kpi label="Stock value (standard cost)" value={formatINR(d.stock_value, 0)} hint={`${d.sku_count} SKUs in ${d.warehouse_count} warehouses`} />
            <Kpi label="Low stock" value={d.low_stock_count} tone={d.low_stock_count ? "warning" : undefined} hint="At or below reorder level" />
            <Kpi label="Below safety stock" value={d.below_safety_count} tone={d.below_safety_count ? "danger" : undefined} />
            <Kpi label="Out of stock" value={d.out_of_stock_count} tone={d.out_of_stock_count ? "danger" : undefined} />
          </>
        ) : (
          <Skeleton className="h-20 sm:col-span-2 lg:col-span-4" />
        )}
      </div>

      <div className="grid items-start gap-6 lg:grid-cols-[minmax(0,1fr)_22rem]">
        <div className="grid gap-6">
          <Panel title="Open alerts" actions={<Link href="/inventory/alerts" className="text-sm font-medium text-indigo hover:underline">All alerts</Link>}>
            <QueryState query={alerts} what="Alerts" isEmpty={(a) => a.items.length === 0} empty="No open alerts." skeleton="h-24">
              {(a) => (
                <ul className="divide-y divide-line">
                  {a.items.map((al) => (
                    <li key={al.id} className="flex flex-wrap items-center gap-2 py-2.5 text-sm">
                      <Badge tone={al.severity === "critical" ? "danger" : "warning"}>{ALERT_RULE_LABELS[al.rule]}</Badge>
                      <span>{al.title}</span>
                      <span className="ml-auto text-xs text-ink-muted">{formatDateTime(al.updated_at)}</span>
                    </li>
                  ))}
                  {a.total > a.items.length && <li className="pt-2.5 text-sm text-ink-muted">and {a.total - a.items.length} more</li>}
                </ul>
              )}
            </QueryState>
          </Panel>

          {canProd && (
            <Panel title="Production on the floor" actions={<Link href="/production" className="text-sm font-medium text-indigo hover:underline">All orders</Link>}>
              <QueryState query={running} what="Production orders" isEmpty={(r) => r.items.length === 0} empty="Nothing released or in progress." skeleton="h-24">
                {(r) => (
                  <Table>
                    <thead>
                      <tr>
                        <Th>Order</Th>
                        <Th>Product</Th>
                        <Th>Status</Th>
                        <Th className="text-right">Done / planned</Th>
                        <Th>Due</Th>
                      </tr>
                    </thead>
                    <tbody>
                      {r.items.map((o) => (
                        <tr key={o.id}>
                          <Td>
                            <Link href={`/production/orders/${o.id}`} className="font-medium text-indigo hover:underline">
                              {o.number}
                            </Link>
                          </Td>
                          <Td>{o.item.sku}</Td>
                          <Td>
                            <ProductionStatusBadge status={o.status} />
                          </Td>
                          <Td className="tabular text-right">
                            {formatQty(o.quantity_completed)} / {formatQty(o.quantity, o.item.uom)}
                          </Td>
                          <Td className="tabular">{formatDate(o.planned_end)}</Td>
                        </tr>
                      ))}
                    </tbody>
                  </Table>
                )}
              </QueryState>
            </Panel>
          )}

          <Panel title="Latest stock movements" actions={<Link href="/inventory/movements" className="text-sm font-medium text-indigo hover:underline">Ledger</Link>}>
            {d ? (
              d.recent_movements.length === 0 ? (
                <p className="text-ink-muted">No movements yet.</p>
              ) : (
                <Table>
                  <tbody>
                    {d.recent_movements.map((t) => (
                      <tr key={t.id}>
                        <Td className="tabular whitespace-nowrap text-ink-muted">{formatDateTime(t.occurred_at)}</Td>
                        <Td>
                          {TXN_LABELS[t.txn_type]} <SourceBadge source={t.data_source} />
                        </Td>
                        <Td>{t.item.sku}</Td>
                        <Td>{t.warehouse.code}</Td>
                        <Td className={cn("tabular text-right", t.direction > 0 ? "text-leaf" : "text-madder")}>
                          {t.direction > 0 ? "+" : "−"}
                          {formatQty(t.quantity, t.item.uom)}
                        </Td>
                      </tr>
                    ))}
                  </tbody>
                </Table>
              )
            ) : (
              <Skeleton className="h-24 w-full" />
            )}
          </Panel>
        </div>

        <div className="grid gap-6">
          {canPO && (
            <Panel title="Purchasing">
              <div className="grid gap-1 text-sm">
                <Count href="/procurement" label="Awaiting approval" value={pending.data?.total} tone="warning" />
                <Count href="/procurement" label="Overdue deliveries" value={overdue.data?.total} tone="danger" />
              </div>
              {overdue.data && overdue.data.items.length > 0 && (
                <ul className="mt-3 grid gap-1 border-t border-line pt-3 text-sm">
                  {overdue.data.items.map((p) => (
                    <li key={p.id} className="flex justify-between gap-2">
                      <Link href={`/procurement/purchase-orders/${p.id}`} className="text-indigo hover:underline">
                        {p.po_number}
                      </Link>
                      <span className="truncate text-ink-muted">{p.supplier.code}</span>
                    </li>
                  ))}
                </ul>
              )}
            </Panel>
          )}
          <Panel title="Build progress">
            <ol className="grid gap-2.5 text-sm">
              {ROADMAP.map((step) => {
                const state = step.phase < CURRENT_PHASE ? "done" : step.phase === CURRENT_PHASE ? "live" : "next";
                return (
                  <li key={step.phase} className="flex items-start gap-3">
                    <span className="tabular w-14 shrink-0 text-ink-muted">Phase {step.phase}</span>
                    <span className={state === "next" ? "text-ink-muted" : "text-ink"}>{step.name}</span>
                    {state === "live" && (
                      <Badge tone="success" className="ml-auto shrink-0">
                        Live
                      </Badge>
                    )}
                  </li>
                );
              })}
            </ol>
          </Panel>
        </div>
      </div>
    </>
  );
}
