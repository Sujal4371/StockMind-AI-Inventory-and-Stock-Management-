"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useState } from "react";

import { ActionDialog } from "@/components/domain/action-dialog";
import { RequisitionStatusBadge } from "@/components/domain/badges";
import { SupplierSelect } from "@/components/domain/pickers";
import { Facts, QueryState } from "@/components/domain/states";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Alert, Badge, Panel } from "@/components/ui/feedback";
import { Field, Input } from "@/components/ui/form";
import { Table, Td, Th } from "@/components/ui/table";
import { api } from "@/lib/api/client";
import type { POOut, RequisitionOut } from "@/lib/api/types";
import { formatQty } from "@/lib/format";
import { usePeople } from "@/lib/people";
import { formatDate, formatDateTime, formatINR } from "@/lib/utils";

type Decision = "submit" | "approve" | "reject" | "cancel";

function ConvertDialog({ pr, onOpenChange }: { pr: RequisitionOut; onOpenChange: (v: boolean) => void }) {
  const queryClient = useQueryClient();
  const [overrides, setOverrides] = useState<Record<string, string>>({});
  const [expected, setExpected] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [created, setCreated] = useState<POOut[] | null>(null);
  const [busy, setBusy] = useState(false);
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const res = await api<{ purchase_orders: POOut[] }>(`/procurement/requisitions/${pr.id}/convert`, {
        method: "POST",
        body: {
          version: pr.version,
          expected_date: expected || null,
          supplier_overrides: Object.fromEntries(Object.entries(overrides).filter(([, v]) => v)),
        },
      });
      setCreated(res.purchase_orders);
      await queryClient.invalidateQueries({ queryKey: ["requisition", pr.id] });
      await queryClient.invalidateQueries({ queryKey: ["requisitions"] });
      await queryClient.invalidateQueries({ queryKey: ["purchase-orders"] });
    } catch (err) {
      setError(err instanceof Error ? err.message : "The requisition couldn't be converted.");
    } finally {
      setBusy(false);
    }
  }
  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent
        title={`Create purchase orders from ${pr.number}`}
        description="One draft PO per supplier. Lines without a suggested supplier go to the item's preferred supplier unless you choose one. Prices come from the suggestion or the supplier's catalogue; nothing is ordered yet."
        className="max-h-[92vh] w-[min(96vw,44rem)] overflow-y-auto"
      >
        {created ? (
          <div className="grid gap-4">
            <Alert tone="success" title={`${created.length} draft purchase order${created.length === 1 ? "" : "s"} created`}>
              <ul className="mt-1">
                {created.map((p) => (
                  <li key={p.id}>
                    <Link href={`/procurement/purchase-orders/${p.id}`} className="text-indigo hover:underline">
                      {p.po_number}
                    </Link>{" "}
                    · {p.supplier.name} · {formatINR(p.total_amount)}
                  </li>
                ))}
              </ul>
            </Alert>
            <div className="flex justify-end">
              <Button onClick={() => onOpenChange(false)}>Done</Button>
            </div>
          </div>
        ) : (
          <form onSubmit={submit} className="grid gap-4" noValidate>
            {error && <Alert tone="danger">{error}</Alert>}
            {pr.lines.map((l) => (
              <div key={l.id} className="grid items-center gap-2 sm:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
                <span className="text-sm">
                  <span className="font-medium">{l.item.sku}</span> · {formatQty(l.quantity, l.item.uom)}
                </span>
                <SupplierSelect
                  aria-label={`Supplier for ${l.item.sku}`}
                  value={overrides[l.id] ?? ""}
                  onChange={(v) => setOverrides((o) => ({ ...o, [l.id]: v }))}
                  placeholder={l.suggested_supplier ? `Suggested: ${l.suggested_supplier.code}` : "Preferred supplier"}
                />
              </div>
            ))}
            <Field id="conv-date" label="Expected date (optional)">
              <Input type="date" value={expected} onChange={(e) => setExpected(e.target.value)} />
            </Field>
            <div className="flex justify-end gap-3">
              <Button type="button" variant="secondary" onClick={() => onOpenChange(false)}>
                Cancel
              </Button>
              <Button type="submit" loading={busy}>
                Create draft POs
              </Button>
            </div>
          </form>
        )}
      </DialogContent>
    </Dialog>
  );
}

const COPY: Record<Decision, { title: string; confirm: string; comment: "none" | "optional" | "required"; danger?: boolean }> = {
  submit: { title: "Submit for approval?", confirm: "Submit", comment: "none" },
  approve: { title: "Approve this requisition?", confirm: "Approve", comment: "optional" },
  reject: { title: "Reject this requisition?", confirm: "Reject", comment: "required", danger: true },
  cancel: { title: "Cancel this requisition?", confirm: "Cancel requisition", comment: "optional", danger: true },
};

export function RequisitionView() {
  const { id } = useParams<{ id: string }>();
  const queryClient = useQueryClient();
  const [decision, setDecision] = useState<Decision | null>(null);
  const [converting, setConverting] = useState(false);
  const nameOf = usePeople();
  const pr = useQuery({ queryKey: ["requisition", id], queryFn: () => api<RequisitionOut>(`/procurement/requisitions/${id}`) });

  return (
    <QueryState query={pr} what="This requisition">
      {(r) => {
        const can = (a: string) => r.allowed_actions.includes(a);
        return (
          <div className="grid gap-6">
            <Panel
              title={r.number}
              actions={
                <div className="flex flex-wrap gap-2">
                  {can("submit") && <Button onClick={() => setDecision("submit")}>Submit for approval</Button>}
                  {can("approve") && <Button onClick={() => setDecision("approve")}>Approve</Button>}
                  {can("reject") && (
                    <Button variant="secondary" onClick={() => setDecision("reject")}>
                      Reject
                    </Button>
                  )}
                  {can("convert") && <Button onClick={() => setConverting(true)}>Create purchase orders</Button>}
                  {can("cancel") && (
                    <Button variant="ghost" onClick={() => setDecision("cancel")}>
                      Cancel
                    </Button>
                  )}
                </div>
              }
            >
              <div className="mb-4 flex flex-wrap gap-2">
                <RequisitionStatusBadge status={r.status} />
                {r.source === "alert" && <Badge tone="warning">Raised from an alert</Badge>}
              </div>
              {r.status === "submitted" && !can("approve") && (
                <Alert tone="info" className="mb-4">
                  Waiting for an approver other than the requester.
                </Alert>
              )}
              <Facts
                items={[
                  ["Requested by", nameOf(r.requested_by)],
                  ["Needed by", formatDate(r.needed_by)],
                  ["Submitted", formatDateTime(r.submitted_at)],
                  ["Decided", r.decided_at ? `${formatDateTime(r.decided_at)} by ${nameOf(r.decided_by)}` : "—"],
                  ["Decision note", r.decision_comment ?? "—"],
                  ["Notes", r.notes ?? "—"],
                ]}
              />
              {r.po_ids.length > 0 && (
                <p className="mt-4 text-sm">
                  Purchase orders:{" "}
                  {r.po_ids.map((pid, n) => (
                    <span key={pid}>
                      {n > 0 && ", "}
                      <Link href={`/procurement/purchase-orders/${pid}`} className="text-indigo hover:underline">
                        open PO {n + 1}
                      </Link>
                    </span>
                  ))}
                </p>
              )}
            </Panel>
            <Panel title="Items requested">
              <Table>
                <thead>
                  <tr>
                    <Th>#</Th>
                    <Th>Item</Th>
                    <Th className="text-right">Quantity</Th>
                    <Th>Suggested supplier</Th>
                    <Th className="text-right">Suggested price</Th>
                  </tr>
                </thead>
                <tbody>
                  {r.lines.map((l) => (
                    <tr key={l.id}>
                      <Td className="tabular text-ink-muted">{l.line_no}</Td>
                      <Td>
                        <span className="font-medium">{l.item.sku}</span>
                        <p className="text-xs text-ink-muted">{l.item.name}</p>
                      </Td>
                      <Td className="tabular text-right">{formatQty(l.quantity, l.item.uom)}</Td>
                      <Td>{l.suggested_supplier?.name ?? "—"}</Td>
                      <Td className="tabular text-right">{l.suggested_unit_price ? formatINR(l.suggested_unit_price) : "—"}</Td>
                    </tr>
                  ))}
                </tbody>
              </Table>
            </Panel>
            {decision && (
              <ActionDialog
                open
                onOpenChange={(v) => !v && setDecision(null)}
                title={COPY[decision].title}
                confirmLabel={COPY[decision].confirm}
                comment={COPY[decision].comment}
                commentLabel={decision === "approve" ? "Comment" : "Reason"}
                danger={COPY[decision].danger}
                onConfirm={async (comment) => {
                  await api(`/procurement/requisitions/${r.id}/${decision}`, { method: "POST", body: { version: r.version, comment } });
                  await queryClient.invalidateQueries({ queryKey: ["requisition", r.id] });
                  await queryClient.invalidateQueries({ queryKey: ["requisitions"] });
                }}
              />
            )}
            {converting && <ConvertDialog pr={r} onOpenChange={setConverting} />}
          </div>
        );
      }}
    </QueryState>
  );
}
