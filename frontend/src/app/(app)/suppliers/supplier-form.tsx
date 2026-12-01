"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { useForm } from "react-hook-form";
import { z } from "zod";

import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Alert } from "@/components/ui/feedback";
import { Field, Input } from "@/components/ui/form";
import { api, ApiError } from "@/lib/api/client";
import type { SupplierOut } from "@/lib/api/types";

const GSTIN = /^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$/;

const schema = z.object({
  code: z
    .string()
    .trim()
    .regex(/^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$/, "1–32 letters, digits, '_' or '-'."),
  name: z.string().trim().min(1, "Enter the supplier's name.").max(255),
  gstin: z
    .string()
    .trim()
    .transform((v) => v.toUpperCase())
    .refine((v) => v === "" || GSTIN.test(v), "Not a valid GSTIN (15 characters, e.g. 27AAPFU0939F1ZV)."),
  contact_name: z.string().trim().max(255),
  email: z.union([z.literal(""), z.string().trim().email("Enter a valid email address.")]),
  phone: z
    .string()
    .trim()
    .refine((v) => v === "" || /^[0-9+()\- ]{6,32}$/.test(v), "Digits, spaces, +, - and brackets."),
  address: z.string().trim().max(1000),
  payment_terms_days: z.coerce.number().int().min(0).max(365),
  default_lead_time_days: z.coerce.number().int().min(0).max(365),
  notes: z.string().trim().max(2000),
});
type Values = z.input<typeof schema>;

const blank = (v: string) => (v === "" ? null : v);

/** Register a supplier (no `supplier`) or edit one. */
export function SupplierDialog({ supplier, onOpenChange }: { supplier?: SupplierOut; onOpenChange: (v: boolean) => void }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [formError, setFormError] = useState<string | null>(null);
  const { register, handleSubmit, formState, setError } = useForm<Values, unknown, z.output<typeof schema>>({
    resolver: zodResolver(schema),
    defaultValues: {
      code: supplier?.code ?? "",
      name: supplier?.name ?? "",
      gstin: supplier?.gstin ?? "",
      contact_name: supplier?.contact_name ?? "",
      email: supplier?.email ?? "",
      phone: supplier?.phone ?? "",
      address: supplier?.address ?? "",
      payment_terms_days: supplier?.payment_terms_days ?? 30,
      default_lead_time_days: supplier?.default_lead_time_days ?? 7,
      notes: supplier?.notes ?? "",
    },
  });
  const onSubmit = handleSubmit(async (v) => {
    setFormError(null);
    const body = {
      name: v.name,
      gstin: blank(v.gstin),
      contact_name: blank(v.contact_name),
      email: blank(v.email),
      phone: blank(v.phone),
      address: blank(v.address),
      payment_terms_days: v.payment_terms_days,
      default_lead_time_days: v.default_lead_time_days,
      notes: blank(v.notes),
    };
    try {
      if (supplier) {
        await api(`/suppliers/${supplier.id}`, { method: "PATCH", body: { ...body, version: supplier.version } });
        await queryClient.invalidateQueries({ queryKey: ["supplier", supplier.id] });
        await queryClient.invalidateQueries({ queryKey: ["suppliers"] });
        onOpenChange(false);
      } else {
        const created = await api<SupplierOut>("/suppliers", { method: "POST", body: { ...body, code: v.code } });
        await queryClient.invalidateQueries({ queryKey: ["suppliers"] });
        onOpenChange(false);
        router.push(`/suppliers/${created.id}`);
      }
    } catch (err) {
      if (err instanceof ApiError && err.code === "DUPLICATE_CODE") setError("code", { message: err.message });
      else if (err instanceof ApiError && err.fieldErrors().gstin) setError("gstin", { message: err.fieldErrors().gstin });
      else setFormError(err instanceof Error ? err.message : "The supplier couldn't be saved.");
    }
  });
  const e = formState.errors;
  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent
        title={supplier ? `Edit ${supplier.code}` : "Register a supplier"}
        description="StockMind never contacts suppliers. These details are for your records and purchase orders."
        className="max-h-[92vh] w-[min(96vw,40rem)] overflow-y-auto"
      >
        <form onSubmit={onSubmit} className="grid gap-4" noValidate>
          {formError && <Alert tone="danger">{formError}</Alert>}
          <div className="grid gap-4 sm:grid-cols-[10rem_minmax(0,1fr)]">
            <Field id="sup-code" label="Code" error={e.code?.message}>
              <Input disabled={Boolean(supplier)} autoComplete="off" {...register("code")} />
            </Field>
            <Field id="sup-name" label="Name" error={e.name?.message}>
              <Input autoComplete="off" {...register("name")} />
            </Field>
          </div>
          <div className="grid gap-4 sm:grid-cols-2">
            <Field id="sup-gstin" label="GSTIN (optional)" error={e.gstin?.message}>
              <Input autoComplete="off" {...register("gstin")} />
            </Field>
            <Field id="sup-contact" label="Contact person (optional)" error={e.contact_name?.message}>
              <Input {...register("contact_name")} />
            </Field>
            <Field id="sup-email" label="Email (optional)" error={e.email?.message}>
              <Input type="email" {...register("email")} />
            </Field>
            <Field id="sup-phone" label="Phone (optional)" error={e.phone?.message}>
              <Input type="tel" {...register("phone")} />
            </Field>
            <Field id="sup-terms" label="Payment terms (days)" error={e.payment_terms_days?.message}>
              <Input inputMode="numeric" {...register("payment_terms_days")} />
            </Field>
            <Field id="sup-lead" label="Usual lead time (days)" hint="Used when an item has no lead time of its own." error={e.default_lead_time_days?.message}>
              <Input inputMode="numeric" {...register("default_lead_time_days")} />
            </Field>
          </div>
          <Field id="sup-address" label="Address (optional)">
            <Input {...register("address")} />
          </Field>
          <Field id="sup-notes" label="Notes (optional)">
            <Input {...register("notes")} />
          </Field>
          <div className="flex justify-end gap-3">
            <Button type="button" variant="secondary" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" loading={formState.isSubmitting}>
              {supplier ? "Save" : "Register supplier"}
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}
