"use client";

import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, Trash2 } from "lucide-react";
import { useState } from "react";

import { SourceBadge } from "@/components/domain/badges";
import { ItemSelect } from "@/components/domain/pickers";
import { QueryState } from "@/components/domain/states";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Alert, Badge, Panel } from "@/components/ui/feedback";
import { Field, Input } from "@/components/ui/form";
import { Pagination, Table, Td, Th } from "@/components/ui/table";
import { api } from "@/lib/api/client";
import type { BomOut, BomSummary, Page } from "@/lib/api/types";
import { formatQty, isValidQty } from "@/lib/format";
import { hasPermission, useSession } from "@/lib/session";
import { formatDate } from "@/lib/utils";

interface Line {
  key: number;
  componentId: string;
  qty: string;
  scrap: string;
}
let nextKey = 1;
const blank = (): Line => ({ key: nextKey++, componentId: "", qty: "", scrap: "0" });

function NewBomDialog({ itemId, onOpenChange }: { itemId?: string; onOpenChange: (v: boolean) => void }) {
  const queryClient = useQueryClient();
  const [item, setItem] = useState(itemId ?? "");
  const [output, setOutput] = useState("1");
  const [lines, setLines] = useState<Line[]>([blank()]);
  const [activate, setActivate] = useState(true);
  const [notes, setNotes] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const update = (key: number, patch: Partial<Line>) => setLines((ls) => ls.map((l) => (l.key === key ? { ...l, ...patch } : l)));

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!item) return setError("Choose what this BOM makes.");
    if (!isValidQty(output)) return setError("The output quantity must be above zero.");
    const filled = lines.filter((l) => l.componentId || l.qty);
    if (filled.length === 0) return setError("Add at least one component.");
    for (const l of filled) {
      if (!l.componentId || !isValidQty(l.qty)) return setError("Each component needs an item and a quantity above zero.");
      if (!/^\d{1,2}(\.\d{1,3})?$/.test(l.scrap || "0")) return setError("Scrap is a percentage below 100, up to 3 decimals.");
    }
    setBusy(true);
    setError(null);
    try {
      await api<BomOut>("/production/boms", {
        method: "POST",
        body: {
          item_id: item,
          output_quantity: output,
          activate,
          notes: notes.trim() || null,
          lines: filled.map((l) => ({ component_item_id: l.componentId, qty_per_output: l.qty, scrap_pct: l.scrap || "0" })),
        },
      });
      await queryClient.invalidateQueries({ queryKey: ["boms"] });
      onOpenChange(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "The BOM couldn't be saved.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent
        title="New bill of materials"
        description="Saved as the next version for the product. Component quantities are in each component's base unit, for the output quantity below; scrap is added on top."
        className="max-h-[92vh] w-[min(96vw,48rem)] overflow-y-auto"
      >
        <form onSubmit={submit} className="grid gap-4" noValidate>
          {error && <Alert tone="danger">{error}</Alert>}
          <div className="grid gap-4 sm:grid-cols-[minmax(0,1fr)_10rem]">
            <Field id="bom-item" label="Makes">
              <ItemSelect value={item} onChange={setItem} types={["finished_good", "semi_finished"]} placeholder="Choose a product" />
            </Field>
            <Field id="bom-output" label="Per output quantity">
              <Input inputMode="decimal" value={output} onChange={(e) => setOutput(e.target.value)} />
            </Field>
          </div>
          {lines.map((l) => (
            <div key={l.key} className="grid gap-2 rounded-md border border-line p-3 sm:grid-cols-[minmax(0,2fr)_7rem_6rem_auto]">
              <ItemSelect aria-label="Component" value={l.componentId} onChange={(v) => update(l.key, { componentId: v })} placeholder="Component" />
              <Input aria-label="Quantity" placeholder="Qty" inputMode="decimal" value={l.qty} onChange={(e) => update(l.key, { qty: e.target.value })} />
              <Input aria-label="Scrap %" placeholder="Scrap %" inputMode="decimal" value={l.scrap} onChange={(e) => update(l.key, { scrap: e.target.value })} />
              <Button type="button" variant="ghost" aria-label="Remove component" disabled={lines.length === 1} onClick={() => setLines((ls) => ls.filter((x) => x.key !== l.key))}>
                <Trash2 aria-hidden />
              </Button>
            </div>
          ))}
          <Button type="button" variant="secondary" size="sm" className="justify-self-start" onClick={() => setLines((ls) => [...ls, blank()])}>
            <Plus aria-hidden /> Component
          </Button>
          <Field id="bom-notes" label="Notes (optional)">
            <Input value={notes} onChange={(e) => setNotes(e.target.value)} />
          </Field>
          <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" checked={activate} onChange={(e) => setActivate(e.target.checked)} />
            Make this the active version (orders released from now on use it; released orders keep theirs)
          </label>
          <div className="flex justify-end gap-3">
            <Button type="button" variant="secondary" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" loading={busy}>
              Save BOM
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function BomDetail({ id, canWrite }: { id: string; canWrite: boolean }) {
  const queryClient = useQueryClient();
  const bom = useQuery({ queryKey: ["boms", id], queryFn: () => api<BomOut>(`/production/boms/${id}`) });
  const activate = useMutation({
    mutationFn: () => api(`/production/boms/${id}/activate`, { method: "POST" }),
    onSettled: () => queryClient.invalidateQueries({ queryKey: ["boms"] }),
  });
  return (
    <QueryState query={bom} what="This BOM" skeleton="h-24">
      {(b) => (
        <div className="grid gap-3 rounded-md bg-greige/60 p-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-sm">
              Quantities for {formatQty(b.output_quantity, b.item.uom)} of {b.item.sku}. &ldquo;Per unit&rdquo; includes scrap.
              {b.notes && <span className="text-ink-muted"> · {b.notes}</span>}
            </p>
            {canWrite && !b.is_active && (
              <Button size="sm" variant="secondary" loading={activate.isPending} onClick={() => activate.mutate()}>
                Make active
              </Button>
            )}
          </div>
          <Table>
            <thead>
              <tr>
                <Th>Component</Th>
                <Th className="text-right">Quantity</Th>
                <Th className="text-right">Scrap</Th>
                <Th className="text-right">Per unit</Th>
              </tr>
            </thead>
            <tbody>
              {b.lines.map((l) => (
                <tr key={l.line_no}>
                  <Td>
                    {l.component.sku} <span className="text-ink-muted">· {l.component.name}</span>
                  </Td>
                  <Td className="tabular text-right">{formatQty(l.qty_per_output, l.component.uom)}</Td>
                  <Td className="tabular text-right">{Number(l.scrap_pct)} %</Td>
                  <Td className="tabular text-right">{formatQty(l.qty_per_unit)}</Td>
                </tr>
              ))}
            </tbody>
          </Table>
        </div>
      )}
    </QueryState>
  );
}

export function BomsView() {
  const { data: me } = useSession();
  const canWrite = hasPermission(me, "production.write");
  const [page, setPage] = useState(1);
  const [item, setItem] = useState("");
  const [activeOnly, setActiveOnly] = useState(true);
  const [open, setOpen] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const params = new URLSearchParams({ page: String(page), page_size: "25" });
  if (item) params.set("item_id", item);
  if (activeOnly) params.set("active_only", "true");
  const boms = useQuery({
    queryKey: ["boms", "list", params.toString()],
    queryFn: () => api<Page<BomSummary>>(`/production/boms?${params}`),
    placeholderData: keepPreviousData,
  });

  return (
    <Panel
      title="Bills of materials"
      description="One active version per product. A new version never changes orders that are already released."
      actions={
        canWrite && (
          <Button onClick={() => setCreating(true)}>
            <Plus aria-hidden /> New BOM
          </Button>
        )
      }
    >
      <div className="mb-4 grid gap-3 sm:grid-cols-3">
        <ItemSelect aria-label="Product" value={item} onChange={(v) => { setItem(v); setPage(1); }} types={["finished_good", "semi_finished"]} placeholder="All products" />
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={activeOnly} onChange={(e) => { setActiveOnly(e.target.checked); setPage(1); }} /> Active versions only
        </label>
      </div>
      <QueryState query={boms} what="BOMs" isEmpty={(d) => d.items.length === 0} empty="No bills of materials yet.">
        {(data) => (
          <>
            <ul className="divide-y divide-line">
              {data.items.map((b) => (
                <li key={b.id} className="py-3">
                  <button type="button" className="flex w-full flex-wrap items-center gap-3 text-left" aria-expanded={open === b.id} onClick={() => setOpen(open === b.id ? null : b.id)}>
                    <span className="font-medium text-indigo">{b.item.sku}</span>
                    <span>{b.item.name}</span>
                    <Badge tone={b.is_active ? "success" : "neutral"}>v{b.version}{b.is_active ? " · active" : ""}</Badge>
                    <SourceBadge source={b.data_source} />
                    <span className="ml-auto text-sm text-ink-muted">
                      {b.line_count} component{b.line_count === 1 ? "" : "s"} · {formatDate(b.created_at)}
                    </span>
                  </button>
                  {open === b.id && (
                    <div className="mt-3">
                      <BomDetail id={b.id} canWrite={canWrite} />
                    </div>
                  )}
                </li>
              ))}
            </ul>
            <Pagination page={data.page} pages={data.pages} total={data.total} onPage={setPage} noun="BOM" />
          </>
        )}
      </QueryState>
      {creating && <NewBomDialog itemId={item || undefined} onOpenChange={setCreating} />}
    </Panel>
  );
}
