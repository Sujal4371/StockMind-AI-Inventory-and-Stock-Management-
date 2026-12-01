"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { useForm, useWatch } from "react-hook-form";

import { Button } from "@/components/ui/button";
import { Alert, Panel, Skeleton } from "@/components/ui/feedback";
import { Field, Input, Select } from "@/components/ui/form";
import { api, ApiError } from "@/lib/api/client";
import type { OrgSettingsOut } from "@/lib/api/types";
import { hasPermission, useSession } from "@/lib/session";
import { formatINR } from "@/lib/utils";

const DAYS = [
  { value: 1, label: "Mon" },
  { value: 2, label: "Tue" },
  { value: 3, label: "Wed" },
  { value: 4, label: "Thu" },
  { value: 5, label: "Fri" },
  { value: 6, label: "Sat" },
  { value: 7, label: "Sun" },
];

const TIMEZONES = ["Asia/Kolkata", "Asia/Dhaka", "Asia/Karachi", "Asia/Dubai", "Asia/Singapore", "Europe/London", "UTC"];

interface FormValues {
  po_approval_threshold_inr: string;
  over_receipt_tolerance_pct: string;
  allow_self_approval: boolean;
  working_days: string[];
  timezone: string;
  firm_fence_days: string;
}

function toForm(data: OrgSettingsOut): FormValues {
  const s = data.settings;
  return {
    po_approval_threshold_inr: String(s.po_approval_threshold_inr),
    over_receipt_tolerance_pct: String(s.over_receipt_tolerance_pct),
    allow_self_approval: Boolean(s.allow_self_approval),
    working_days: (s.working_days ?? []).map(String),
    timezone: s.timezone ?? "Asia/Kolkata",
    firm_fence_days: String(s.firm_fence_days),
  };
}

export default function OrganisationSettingsPage() {
  const queryClient = useQueryClient();
  const { data: me } = useSession();
  const canEdit = hasPermission(me, "org.settings.manage");
  const [saved, setSaved] = useState(false);

  const settings = useQuery({ queryKey: ["settings"], queryFn: () => api<OrgSettingsOut>("/settings") });
  const form = useForm<FormValues>();
  const { register, handleSubmit, reset, control, setError, formState } = form;
  const thresholdValue = useWatch({ control, name: "po_approval_threshold_inr" });

  useEffect(() => {
    if (settings.data) reset(toForm(settings.data));
  }, [settings.data, reset]);

  const save = useMutation({
    mutationFn: (v: FormValues) =>
      api<OrgSettingsOut>("/settings", {
        method: "PATCH",
        body: {
          version: settings.data!.version,
          po_approval_threshold_inr: v.po_approval_threshold_inr,
          over_receipt_tolerance_pct: v.over_receipt_tolerance_pct,
          allow_self_approval: v.allow_self_approval,
          working_days: v.working_days.map(Number),
          timezone: v.timezone,
          firm_fence_days: Number(v.firm_fence_days),
        },
      }),
    onSuccess: (data) => {
      queryClient.setQueryData(["settings"], data);
      setSaved(true);
    },
    onError: (err) => {
      if (err instanceof ApiError) {
        for (const [field, message] of Object.entries(err.fieldErrors())) {
          setError(field as keyof FormValues, { message });
        }
      }
    },
  });

  if (settings.isPending) return <Skeleton className="h-96 w-full max-w-3xl" />;
  if (settings.isError) {
    return <Alert tone="danger" title="Settings couldn't be loaded">{settings.error.message}</Alert>;
  }

  const threshold = Number(thresholdValue || 0);
  const e = formState.errors;
  const conflict = save.error instanceof ApiError && save.error.code === "VERSION_CONFLICT";

  return (
    <form
      className="grid max-w-3xl gap-6"
      onSubmit={handleSubmit((v) => {
        setSaved(false);
        save.mutate(v);
      })}
      noValidate
    >
      {!canEdit && (
        <Alert tone="info">Only administrators can change these policies. You can view them.</Alert>
      )}
      {conflict && (
        <Alert tone="warning" title="Someone else changed these settings">
          <span>Reload to see their changes, then apply yours again. </span>
          <Button type="button" variant="link" onClick={() => void settings.refetch()}>
            Reload settings
          </Button>
        </Alert>
      )}
      {save.isError && !conflict && <Alert tone="danger">{(save.error as Error).message}</Alert>}
      {saved && !formState.isDirty && <Alert tone="success">Policies saved.</Alert>}

      <fieldset disabled={!canEdit} className="grid gap-6">
        <Panel title="Purchasing" description="Applied when purchase orders are approved and received (Phase 3).">
          <div className="grid gap-5 sm:grid-cols-2">
            <Field
              id="po_approval_threshold_inr"
              label="Owner approval above (₹)"
              hint={`Orders above ${formatINR(threshold, 0)} need a business owner or administrator.`}
              error={e.po_approval_threshold_inr?.message}
            >
              <Input inputMode="decimal" className="tabular" {...register("po_approval_threshold_inr")} />
            </Field>
            <Field
              id="over_receipt_tolerance_pct"
              label="Over-receipt tolerance (%)"
              hint="How much more than ordered may be accepted at goods receipt. 0 to 20."
              error={e.over_receipt_tolerance_pct?.message}
            >
              <Input inputMode="decimal" className="tabular" {...register("over_receipt_tolerance_pct")} />
            </Field>
          </div>
          <label className="mt-5 flex items-start gap-3 text-sm">
            <input type="checkbox" className="mt-0.5 size-4 accent-indigo" {...register("allow_self_approval")} />
            <span>
              <span className="font-medium">Allow administrators to approve their own orders</span>
              <span className="block text-ink-muted">
                Meant for one-person demo organisations. Each such approval is logged with a reason.
              </span>
            </span>
          </label>
        </Panel>

        <Panel title="Calendar and planning" description="Used by forecasting and the Digital Twin.">
          <div className="grid gap-5">
            <fieldset>
              <legend className="text-sm font-medium">Working days</legend>
              <div className="mt-2 flex flex-wrap gap-2">
                {DAYS.map((d) => (
                  <label
                    key={d.value}
                    className="flex cursor-pointer items-center gap-2 rounded-md border border-line-strong px-3 py-1.5 text-sm has-[:checked]:border-indigo has-[:checked]:bg-indigo-soft has-[:checked]:text-indigo"
                  >
                    <input
                      type="checkbox"
                      value={String(d.value)}
                      className="size-4 accent-indigo"
                      {...register("working_days", { validate: (v) => v.length > 0 || "Pick at least one day." })}
                    />
                    {d.label}
                  </label>
                ))}
              </div>
              {e.working_days && <p className="mt-1.5 text-sm text-madder">{e.working_days.message}</p>}
            </fieldset>
            <div className="grid gap-5 sm:grid-cols-2">
              <Field id="timezone" label="Time zone" error={e.timezone?.message}>
                <Select {...register("timezone")}>
                  {TIMEZONES.map((tz) => (
                    <option key={tz} value={tz}>
                      {tz}
                    </option>
                  ))}
                </Select>
              </Field>
              <Field
                id="firm_fence_days"
                label="Firm planning window (days)"
                hint="Inside this window, production orders alone define demand. 0 to 90."
                error={e.firm_fence_days?.message}
              >
                <Input inputMode="numeric" className="tabular" {...register("firm_fence_days")} />
              </Field>
            </div>
          </div>
        </Panel>
      </fieldset>

      {canEdit && (
        <div className="flex gap-3">
          <Button type="submit" loading={save.isPending} disabled={!formState.isDirty}>
            Save policies
          </Button>
          <Button
            type="button"
            variant="secondary"
            disabled={!formState.isDirty}
            onClick={() => settings.data && reset(toForm(settings.data))}
          >
            Discard changes
          </Button>
        </div>
      )}
    </form>
  );
}
