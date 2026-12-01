"use client";

import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useState } from "react";

import { QueryState } from "@/components/domain/states";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Alert, Badge, Panel } from "@/components/ui/feedback";
import { Field, Input, Select } from "@/components/ui/form";
import { Pagination } from "@/components/ui/table";
import { api, newIdempotencyKey } from "@/lib/api/client";
import { ALERT_RULE_LABELS, type AlertOut, type AlertRule, type Page } from "@/lib/api/types";
import { formatQty, isValidQty } from "@/lib/format";
import { usePeople } from "@/lib/people";
import { hasPermission, useSession } from "@/lib/session";
import { formatDateTime } from "@/lib/utils";

type Evidence = {
  rule?: string;
  uom?: string;
  values?: Record<string, string | null>;
  item?: { id: string; sku: string; name: string };
  warehouse?: { code: string };
  po?: { id: string; po_number: string };
  lines?: { line_no: number; expected_date: string; days_overdue: number; open_qty: string }[];
  computed_at?: string;
};

const VALUE_LABELS: Record<string, string> = {
  on_hand: "On hand",
  reserved: "Reserved",
  available: "Available",
  reorder_level: "Reorder level",
  safety_stock: "Safety stock",
};

function EvidenceView({ alert }: { alert: AlertOut }) {
  const ev = alert.evidence as Evidence;
  if (alert.rule === "PO_OVERDUE") {
    return (
      <div className="text-sm">
        {ev.po && (
          <Link href={`/procurement/purchase-orders/${ev.po.id}`} className="font-medium text-indigo hover:underline">
            {ev.po.po_number}
          </Link>
        )}
        <ul className="mt-1 text-ink-muted">
          {ev.lines?.map((l) => (
            <li key={l.line_no}>
              Line {l.line_no}: {formatQty(l.open_qty)} open, expected {l.expected_date} ({l.days_overdue} days late)
            </li>
          ))}
        </ul>
      </div>
    );
  }
  return (
    <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-sm sm:grid-cols-5">
      {Object.entries(ev.values ?? {}).map(([k, v]) => (
        <div key={k}>
          <dt className="text-xs text-ink-muted">{VALUE_LABELS[k] ?? k}</dt>
          <dd className="tabular">{formatQty(v, v === null ? undefined : ev.uom)}</dd>
        </div>
      ))}
    </dl>
  );
}

function RequisitionDialog({ alert, onOpenChange }: { alert: AlertOut; onOpenChange: (v: boolean) => void }) {
  const ev = alert.evidence as Evidence;
  const [qty, setQty] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [key] = useState(newIdempotencyKey);
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!isValidQty(qty)) return setError("Enter a quantity above zero.");
    setBusy(true);
    setError(null);
    try {
      const pr = await api<{ id: string; number: string }>("/procurement/requisitions", {
        method: "POST",
        idempotencyKey: key,
        body: { source: "alert", source_ref: alert.id, lines: [{ item_id: alert.item_id, quantity: qty }] },
      });
      setDone(pr.number);
    } catch (err) {
      setError(err instanceof Error ? err.message : "The requisition couldn't be created.");
    } finally {
      setBusy(false);
    }
  }
  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent
        title={`Request more ${ev.item?.sku ?? "stock"}`}
        description="Creates a draft purchase requisition linked to this alert. Someone with approval rights reviews it before any order is placed."
      >
        {done ? (
          <div className="grid gap-4">
            <Alert tone="success" title={`Requisition ${done} created as a draft`}>
              Submit it for approval from Procurement → Requisitions.
            </Alert>
            <div className="flex justify-end gap-3">
              <Button variant="secondary" asChild>
                <Link href="/procurement/requisitions">Open requisitions</Link>
              </Button>
              <Button onClick={() => onOpenChange(false)}>Done</Button>
            </div>
          </div>
        ) : (
          <form onSubmit={submit} className="grid gap-4" noValidate>
            {error && <Alert tone="danger">{error}</Alert>}
            <Field id="req-qty" label={`Quantity (${ev.uom ?? "base unit"})`}>
              <Input inputMode="decimal" value={qty} onChange={(e) => setQty(e.target.value)} />
            </Field>
            <div className="flex justify-end gap-3">
              <Button type="button" variant="secondary" onClick={() => onOpenChange(false)}>
                Cancel
              </Button>
              <Button type="submit" loading={busy}>
                Create draft requisition
              </Button>
            </div>
          </form>
        )}
      </DialogContent>
    </Dialog>
  );
}

function AlertActions({ alert }: { alert: AlertOut }) {
  const queryClient = useQueryClient();
  const act = useMutation({
    mutationFn: (action: "acknowledge" | "resolve") => api(`/alerts/${alert.id}/${action}`, { method: "POST" }),
    onSettled: () => queryClient.invalidateQueries({ queryKey: ["alerts"] }),
  });
  if (alert.status === "resolved") return null;
  return (
    <div className="flex gap-2">
      {alert.status === "open" && (
        <Button size="sm" variant="secondary" loading={act.isPending} onClick={() => act.mutate("acknowledge")}>
          Acknowledge
        </Button>
      )}
      <Button size="sm" variant="ghost" loading={act.isPending} onClick={() => act.mutate("resolve")} title="Raised again at the next check if the condition still holds">
        Dismiss
      </Button>
    </div>
  );
}

export function AlertsView() {
  const { data: me } = useSession();
  const nameOf = usePeople();
  const canRequest = hasPermission(me, "requisition.create");
  const [page, setPage] = useState(1);
  const [status, setStatus] = useState<"active" | "resolved">("active");
  const [rule, setRule] = useState<AlertRule | "">("");
  const [requesting, setRequesting] = useState<AlertOut | null>(null);
  const params = new URLSearchParams({ page: String(page), page_size: "20" });
  if (status === "resolved") params.set("status", "resolved");
  if (rule) params.set("rule", rule);
  const alerts = useQuery({
    queryKey: ["alerts", params.toString()],
    queryFn: () => api<Page<AlertOut>>(`/alerts?${params}`),
    placeholderData: keepPreviousData,
  });

  return (
    <Panel
      title="Alerts"
      description="Raised by fixed rules on recorded data. Each shows the values it was based on and clears itself when the condition no longer holds."
    >
      <div className="mb-4 grid gap-3 sm:grid-cols-3">
        <Select aria-label="Status" value={status} onChange={(e) => { setStatus(e.target.value as "active" | "resolved"); setPage(1); }}>
          <option value="active">Open and acknowledged</option>
          <option value="resolved">Resolved</option>
        </Select>
        <Select aria-label="Rule" value={rule} onChange={(e) => { setRule(e.target.value as AlertRule | ""); setPage(1); }}>
          <option value="">All rules</option>
          {(Object.keys(ALERT_RULE_LABELS) as AlertRule[]).map((r) => (
            <option key={r} value={r}>
              {ALERT_RULE_LABELS[r]}
            </option>
          ))}
        </Select>
      </div>
      <QueryState query={alerts} what="Alerts" isEmpty={(d) => d.items.length === 0} empty={status === "active" ? "No open alerts. Stock and orders are within their limits." : "No resolved alerts."}>
        {(data) => (
          <>
            <ul className="divide-y divide-line">
              {data.items.map((a) => (
                <li key={a.id} className="grid gap-2 py-4">
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge tone={a.severity === "critical" ? "danger" : a.severity === "warning" ? "warning" : "neutral"}>
                      {a.severity === "critical" ? "Critical" : a.severity === "warning" ? "Warning" : "Info"}
                    </Badge>
                    <Badge tone="neutral">{ALERT_RULE_LABELS[a.rule]}</Badge>
                    {a.status === "acknowledged" && <Badge tone="indigo">Acknowledged by {nameOf(a.acknowledged_by)}</Badge>}
                    <span className="font-medium">{a.title}</span>
                  </div>
                  <EvidenceView alert={a} />
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <p className="text-xs text-ink-muted">
                      Rule: {(a.evidence as Evidence).rule ?? a.rule} · raised {formatDateTime(a.created_at)} · checked{" "}
                      {formatDateTime(a.updated_at)}
                    </p>
                    <div className="flex gap-2">
                      {canRequest && a.item_id && a.rule !== "PO_OVERDUE" && a.status !== "resolved" && (
                        <Button size="sm" variant="secondary" onClick={() => setRequesting(a)}>
                          Request purchase
                        </Button>
                      )}
                      <AlertActions alert={a} />
                    </div>
                  </div>
                </li>
              ))}
            </ul>
            <Pagination page={data.page} pages={data.pages} total={data.total} onPage={setPage} noun="alert" />
          </>
        )}
      </QueryState>
      {requesting && <RequisitionDialog alert={requesting} onOpenChange={(v) => !v && setRequesting(null)} />}
    </Panel>
  );
}
