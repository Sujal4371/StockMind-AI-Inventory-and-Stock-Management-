"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";

import { ItemSelect, WarehouseSelect } from "@/components/domain/pickers";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Alert } from "@/components/ui/feedback";
import { Field, Input, Select } from "@/components/ui/form";
import { api, ApiError, newIdempotencyKey } from "@/lib/api/client";
import {
  MOVEMENT_LABELS,
  REASON_LABELS,
  type ConversionOut,
  type MovementType,
  type PostingOut,
  type ReasonCode,
} from "@/lib/api/types";
import { isValidQty } from "@/lib/format";
import { hasPermission, useSession } from "@/lib/session";

const TYPE_PERMISSION: Partial<Record<MovementType, string>> = {
  issue: "stock.post",
  transfer: "stock.post",
  adjustment_in: "stock.adjust",
  adjustment_out: "stock.adjust",
  scrap: "stock.adjust",
  opening_balance: "stock.adjust",
};
const REASONS: ReasonCode[] = ["count_correction", "damage", "expiry", "found", "other"];

/** Stock types a user can post from inventory screens (production postings live on the order). */
export function allowedMovementTypes(permissions: string[] | undefined): MovementType[] {
  return (Object.keys(TYPE_PERMISSION) as MovementType[]).filter((t) =>
    permissions?.includes(TYPE_PERMISSION[t]!),
  );
}

export function invalidateStock(queryClient: ReturnType<typeof useQueryClient>) {
  for (const key of ["balances", "transactions", "inventory-dashboard", "alerts", "item"]) {
    void queryClient.invalidateQueries({ queryKey: [key] });
  }
}

export function MovementDialog({
  open,
  onOpenChange,
  itemId: presetItem,
  warehouseId: presetWarehouse,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  itemId?: string;
  warehouseId?: string;
}) {
  const { data: me } = useSession();
  const queryClient = useQueryClient();
  const types = allowedMovementTypes(me?.permissions);
  const [type, setType] = useState<MovementType>(types[0] ?? "issue");
  const [itemId, setItemId] = useState(presetItem ?? "");
  const [warehouseId, setWarehouseId] = useState(presetWarehouse ?? "");
  const [toWarehouseId, setToWarehouseId] = useState("");
  const [quantity, setQuantity] = useState("");
  const [uomId, setUomId] = useState("");
  const [reason, setReason] = useState<ReasonCode | "">("");
  const [notes, setNotes] = useState("");
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // One key per dialog session: a double submit can't post the movement twice.
  const idempotencyKey = useMemo(() => newIdempotencyKey(), [open]); // eslint-disable-line react-hooks/exhaustive-deps

  const conversions = useQuery({
    queryKey: ["item", itemId, "conversions"],
    queryFn: () => api<ConversionOut[]>(`/items/${itemId}/uom-conversions`),
    enabled: Boolean(itemId) && open,
  });

  const needsReason = type === "adjustment_in" || type === "adjustment_out";

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    const errs: Record<string, string> = {};
    if (!itemId) errs.item = "Choose an item.";
    if (!warehouseId) errs.warehouse = "Choose a warehouse.";
    if (type === "transfer" && !toWarehouseId) errs.to = "Choose where the stock goes.";
    if (type === "transfer" && toWarehouseId === warehouseId) errs.to = "Pick a different warehouse.";
    if (!isValidQty(quantity)) errs.quantity = "Enter a quantity above zero (up to 4 decimals).";
    if (needsReason && !reason) errs.reason = "Adjustments need a reason.";
    setErrors(errs);
    if (Object.keys(errs).length) return;
    setBusy(true);
    setFormError(null);
    try {
      await api<PostingOut>("/inventory/transactions", {
        method: "POST",
        idempotencyKey,
        body: {
          type,
          item_id: itemId,
          warehouse_id: warehouseId,
          to_warehouse_id: type === "transfer" ? toWarehouseId : undefined,
          quantity: quantity.trim(),
          uom_id: uomId || undefined,
          reason_code: reason || undefined,
          notes: notes.trim() || undefined,
        },
      });
      invalidateStock(queryClient);
      setQuantity("");
      setNotes("");
      onOpenChange(false);
    } catch (err) {
      setFormError(
        err instanceof ApiError && err.code === "OPENING_BALANCE_EXISTS"
          ? "This item already has stock history here. Use an adjustment instead."
          : err instanceof Error
            ? err.message
            : "The movement couldn't be recorded.",
      );
    } finally {
      setBusy(false);
    }
  }

  if (types.length === 0) {
    return (
      <Dialog open={open} onOpenChange={onOpenChange}>
        <DialogContent title="Record a stock movement">
          <Alert tone="info">Your role can view stock but not record movements.</Alert>
        </DialogContent>
      </Dialog>
    );
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        title="Record a stock movement"
        description="Posted straight to the ledger. Stock can't go below zero; a mistake is corrected with a reversing entry."
        className="max-h-[92vh] overflow-y-auto"
      >
        <form onSubmit={submit} className="grid gap-4" noValidate>
          {formError && <Alert tone="danger">{formError}</Alert>}
          <Field id="mv-type" label="Movement">
            <Select value={type} onChange={(e) => setType(e.target.value as MovementType)}>
              {types.map((t) => (
                <option key={t} value={t}>
                  {MOVEMENT_LABELS[t]}
                </option>
              ))}
            </Select>
          </Field>
          <Field id="mv-item" label="Item" error={errors.item}>
            <ItemSelect
              value={itemId}
              onChange={(v) => {
                setItemId(v);
                setUomId("");
              }}
            />
          </Field>
          <div className="grid gap-4 sm:grid-cols-2">
            <Field id="mv-wh" label={type === "transfer" ? "From warehouse" : "Warehouse"} error={errors.warehouse}>
              <WarehouseSelect value={warehouseId} onChange={setWarehouseId} />
            </Field>
            {type === "transfer" && (
              <Field id="mv-to" label="To warehouse" error={errors.to}>
                <WarehouseSelect value={toWarehouseId} onChange={setToWarehouseId} />
              </Field>
            )}
          </div>
          <div className="grid gap-4 sm:grid-cols-2">
            <Field id="mv-qty" label="Quantity" error={errors.quantity}>
              <Input inputMode="decimal" autoComplete="off" value={quantity} onChange={(e) => setQuantity(e.target.value)} />
            </Field>
            <Field id="mv-uom" label="Unit" hint={conversions.data?.length ? undefined : "Base unit"}>
              <Select value={uomId} onChange={(e) => setUomId(e.target.value)} disabled={!conversions.data?.length}>
                <option value="">Base unit</option>
                {conversions.data?.map((c) => (
                  <option key={c.uom_id} value={c.uom_id}>
                    {c.uom_code} (= {Number(c.factor_to_base)} base)
                  </option>
                ))}
              </Select>
            </Field>
          </div>
          {(needsReason || type === "scrap") && (
            <Field id="mv-reason" label={needsReason ? "Reason" : "Reason (optional)"} error={errors.reason}>
              <Select value={reason} onChange={(e) => setReason(e.target.value as ReasonCode)}>
                <option value="">Choose a reason</option>
                {REASONS.map((r) => (
                  <option key={r} value={r}>
                    {REASON_LABELS[r]}
                  </option>
                ))}
              </Select>
            </Field>
          )}
          <Field id="mv-notes" label="Notes (optional)">
            <Input value={notes} maxLength={500} onChange={(e) => setNotes(e.target.value)} />
          </Field>
          <div className="flex justify-end gap-3">
            <Button type="button" variant="secondary" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" loading={busy}>
              Post movement
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

export function useCanMoveStock(): boolean {
  const { data: me } = useSession();
  return hasPermission(me, "stock.post") || hasPermission(me, "stock.adjust");
}
