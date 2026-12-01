"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import { useForm } from "react-hook-form";
import { z } from "zod";

import { Button } from "@/components/ui/button";
import { Alert } from "@/components/ui/feedback";
import { Field, Input } from "@/components/ui/form";
import { api, ApiError } from "@/lib/api/client";

const schema = z
  .object({
    password: z.string().min(10, "Use at least 10 characters.").max(128),
    confirm: z.string(),
  })
  .refine((v) => v.password === v.confirm, { path: ["confirm"], message: "Passwords don't match." });

function ResetForm() {
  const router = useRouter();
  const token = useSearchParams().get("token");
  const [formError, setFormError] = useState<string | null>(null);
  const { register, handleSubmit, formState, setError } = useForm<z.infer<typeof schema>>({
    resolver: zodResolver(schema),
  });

  const onSubmit = handleSubmit(async (v) => {
    setFormError(null);
    try {
      await api("/auth/password-reset/confirm", {
        method: "POST",
        body: { token, new_password: v.password },
      });
      router.replace("/login?reset=1");
    } catch (err) {
      if (err instanceof ApiError && err.code === "WEAK_PASSWORD") {
        setError("password", { message: err.message });
      } else {
        setFormError(err instanceof ApiError ? err.message : "Reset failed. Try again.");
      }
    }
  });

  if (!token) {
    return (
      <Alert tone="danger" title="This link is incomplete" className="mt-5">
        Open the full reset link, or{" "}
        <Link href="/forgot-password" className="font-medium underline">
          create a new one
        </Link>
        .
      </Alert>
    );
  }

  return (
    <>
      {formError && (
        <Alert tone="danger" className="mt-5">
          {formError}{" "}
          <Link href="/forgot-password" className="font-medium underline">
            Create a new link
          </Link>
        </Alert>
      )}
      <form onSubmit={onSubmit} className="mt-6 grid gap-4" noValidate>
        <Field
          id="password"
          label="New password"
          hint="At least 10 characters. Avoid common passwords."
          error={formState.errors.password?.message}
        >
          <Input type="password" autoComplete="new-password" autoFocus {...register("password")} />
        </Field>
        <Field id="confirm" label="Confirm new password" error={formState.errors.confirm?.message}>
          <Input type="password" autoComplete="new-password" {...register("confirm")} />
        </Field>
        <Button type="submit" size="lg" loading={formState.isSubmitting}>
          Change password
        </Button>
      </form>
    </>
  );
}

export default function ResetPasswordPage() {
  return (
    <>
      <h1 className="text-xl font-semibold">Choose a new password</h1>
      <p className="mt-1 text-sm text-ink-muted">You’ll be signed out on every other device.</p>
      <Suspense>
        <ResetForm />
      </Suspense>
    </>
  );
}
