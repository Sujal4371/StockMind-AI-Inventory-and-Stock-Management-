"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Fragment, useState } from "react";

import { Button } from "@/components/ui/button";
import { Alert, Panel, Skeleton } from "@/components/ui/feedback";
import { Select } from "@/components/ui/form";
import { Pagination, Table, Td, Th } from "@/components/ui/table";
import { api } from "@/lib/api/client";
import type { AuditLogOut, Page } from "@/lib/api/types";
import { usePeople } from "@/lib/people";
import { hasPermission, useSession } from "@/lib/session";
import { formatDateTime } from "@/lib/utils";

const ACTION_GROUPS: Record<string, Record<string, string>> = {
  "Accounts and policies": {
    "auth.register": "Organisation created",
    "auth.login": "Signed in",
    "auth.login_failed": "Failed sign-in",
    "auth.logout": "Signed out",
    "auth.refresh_reuse_detected": "Session revoked (token reuse)",
    "auth.password_reset_requested": "Password reset requested",
    "auth.password_reset": "Password reset",
    "user.create": "User added",
    "user.update": "User changed",
    "user.deactivate": "User deactivated",
    "user.reactivate": "User reactivated",
    "settings.update": "Policies changed",
    "demo.seed": "Demo data generated",
  },
  "Items and warehouses": {
    "item.create": "Item added",
    "item.update": "Item changed",
    "item.import": "Items imported (CSV)",
    "item.conversion.set": "Unit conversion set",
    "item.conversion.delete": "Unit conversion removed",
    "category.create": "Category added",
    "uom.create": "Unit added",
    "warehouse.create": "Warehouse added",
    "warehouse.update": "Warehouse changed",
    "stock_policy.set": "Reorder policy set",
  },
  Stock: {
    "stock.issue": "Stock issued",
    "stock.transfer": "Stock transferred",
    "stock.adjustment_in": "Adjustment (in)",
    "stock.adjustment_out": "Adjustment (out)",
    "stock.scrap": "Scrap written off",
    "stock.opening_balance": "Opening balance",
    "stock.production_consumption": "Production consumption",
    "stock.production_output": "Production output",
    "stock.reverse": "Movement reversed",
    "alert.acknowledge": "Alert acknowledged",
    "alert.resolve": "Alert dismissed",
  },
  "Suppliers and purchasing": {
    "supplier.create": "Supplier added",
    "supplier.update": "Supplier changed",
    "supplier_item.set": "Catalogue price set",
    "supplier_item.delete": "Catalogue entry removed",
    "quotation.create": "Quotation recorded",
    "quotation.update": "Quotation changed",
    "quotation.accept": "Quotation accepted",
    "quotation.reject": "Quotation rejected",
    "requisition.create": "Requisition raised",
    "requisition.update": "Requisition changed",
    "requisition.submit": "Requisition submitted",
    "requisition.approved": "Requisition approved",
    "requisition.rejected": "Requisition rejected",
    "requisition.cancel": "Requisition cancelled",
    "requisition.convert": "Requisition converted to POs",
    "purchase_order.create": "PO created",
    "purchase_order.update": "PO changed",
    "purchase_order.pending_approval": "PO submitted for approval",
    "purchase_order.draft": "PO sent back to draft",
    "purchase_order.approved": "PO approved",
    "purchase_order.ordered": "PO sent to supplier",
    "purchase_order.expected_date": "PO delivery date revised",
    "purchase_order.partially_received": "PO partly received",
    "purchase_order.received": "PO fully received or closed",
    "purchase_order.cancelled": "PO cancelled",
    "goods_receipt.create": "Goods received (GRN)",
  },
  Production: {
    "bom.create": "BOM version added",
    "bom.activate": "BOM version activated",
    "production_line.create": "Line added",
    "production_line.update": "Line changed",
    "holiday.create": "Holiday added",
    "holiday.delete": "Holiday removed",
    "production_order.create": "Production order created",
    "production_order.update": "Production order changed",
    "production_order.plan": "Production order planned",
    "production_order.release": "Production order released",
    "production_order.reserve": "Materials reserved",
    "production_order.start": "Production started",
    "production_order.consume": "Materials consumed",
    "production_order.output": "Output reported",
    "production_order.complete": "Production order completed",
    "production_order.cancel": "Production order cancelled",
  },
};
const ACTIONS: Record<string, string> = Object.assign({}, ...Object.values(ACTION_GROUPS));

function show(value: unknown): string {
  if (value === null || value === undefined) return "—";
  return typeof value === "string" ? value : JSON.stringify(value);
}

function Changes({ entry }: { entry: AuditLogOut }) {
  const before = entry.before ?? null;
  const after = entry.after ?? {};
  const keys = Array.from(new Set([...Object.keys(before ?? {}), ...Object.keys(after)]));
  if (keys.length === 0) return <p className="text-ink-muted">No field changes recorded.</p>;
  if (!before) {
    return (
      <dl className="grid max-w-2xl grid-cols-[10rem_minmax(0,1fr)] gap-x-6 gap-y-1 text-sm">
        {keys.map((k) => (
          <Fragment key={k}>
            <dt className="text-ink-muted">{k}</dt>
            <dd className="break-words">{show(after[k])}</dd>
          </Fragment>
        ))}
      </dl>
    );
  }
  return (
    <table className="max-w-3xl text-sm">
      <thead>
        <tr className="text-left text-ink-muted">
          <th className="w-40 pb-1 pr-6 font-medium">Field</th>
          <th className="pb-1 pr-6 font-medium">Before</th>
          <th className="pb-1 font-medium">After</th>
        </tr>
      </thead>
      <tbody>
        {keys.map((k) => {
          const changed = JSON.stringify(before[k] ?? null) !== JSON.stringify(after[k] ?? null);
          return (
            <tr key={k} className={changed ? "" : "text-ink-muted"}>
              <td className="py-0.5 pr-6">{k}</td>
              <td className={`py-0.5 pr-6 ${changed ? "text-madder line-through decoration-madder/40" : ""}`}>
                {show(before[k])}
              </td>
              <td className={`py-0.5 ${changed ? "font-medium text-leaf" : ""}`}>{show(after[k])}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

export default function AuditPage() {
  const { data: me } = useSession();
  const [page, setPage] = useState(1);
  const [action, setAction] = useState("");
  const [open, setOpen] = useState<string | null>(null);
  const allowed = hasPermission(me, "audit.read");
  const nameOf = usePeople();

  const logs = useQuery({
    queryKey: ["audit", page, action],
    queryFn: () =>
      api<Page<AuditLogOut>>(`/audit-logs?page=${page}&page_size=25${action ? `&action=${action}` : ""}`),
    enabled: allowed,
    placeholderData: keepPreviousData,
  });

  if (!allowed) return <Alert tone="info">The audit log is available to administrators and business owners.</Alert>;

  return (
    <Panel title="Audit log" description="Entries can't be edited or deleted, by anyone.">
      <div className="mb-3 max-w-xs">
        <Select
          aria-label="Filter by event"
          value={action}
          onChange={(ev) => {
            setAction(ev.target.value);
            setPage(1);
          }}
        >
          <option value="">All events</option>
          {Object.entries(ACTION_GROUPS).map(([group, actions]) => (
            <optgroup key={group} label={group}>
              {Object.entries(actions).map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </optgroup>
          ))}
        </Select>
      </div>
      {logs.isPending ? (
        <Skeleton className="h-48 w-full" />
      ) : logs.isError ? (
        <Alert tone="danger" title="The audit log couldn't be loaded">
          {logs.error.message}
        </Alert>
      ) : logs.data.items.length === 0 ? (
        <p className="py-6 text-ink-muted">No events recorded{action ? " for this filter" : ""}.</p>
      ) : (
        <>
          <Table>
            <thead>
              <tr>
                <Th>When</Th>
                <Th>Event</Th>
                <Th>By</Th>
                <Th>From IP</Th>
                <Th className="text-right">
                  <span className="sr-only">Details</span>
                </Th>
              </tr>
            </thead>
            <tbody>
              {logs.data.items.map((entry) => (
                <Fragment key={entry.id}>
                  <tr>
                    <Td className="tabular whitespace-nowrap text-ink-muted">{formatDateTime(entry.created_at)}</Td>
                    <Td>{ACTIONS[entry.action] ?? entry.action}</Td>
                    <Td className="text-ink-muted">{entry.actor_type === "system" ? "System" : nameOf(entry.user_id)}</Td>
                    <Td className="tabular text-ink-muted">{entry.ip ?? "—"}</Td>
                    <Td className="text-right">
                      {(entry.before || entry.after) && (
                        <Button
                          size="sm"
                          variant="ghost"
                          aria-expanded={open === entry.id}
                          onClick={() => setOpen(open === entry.id ? null : entry.id)}
                        >
                          {open === entry.id ? "Hide changes" : "Show changes"}
                        </Button>
                      )}
                    </Td>
                  </tr>
                  {open === entry.id && (
                    <tr>
                      <td colSpan={5} className="border-b border-line bg-greige/60 px-3 py-3">
                        <Changes entry={entry} />
                      </td>
                    </tr>
                  )}
                </Fragment>
              ))}
            </tbody>
          </Table>
          <Pagination page={logs.data.page} pages={logs.data.pages} total={logs.data.total} onPage={setPage} noun="event" />
        </>
      )}
    </Panel>
  );
}
