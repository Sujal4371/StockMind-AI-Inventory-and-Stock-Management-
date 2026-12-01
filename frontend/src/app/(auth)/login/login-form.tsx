"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";
import { useForm } from "react-hook-form";
import { z } from "zod";

import { Button } from "@/components/ui/button";
import { Alert } from "@/components/ui/feedback";
import { Field, Input } from "@/components/ui/form";
import { api, ApiError } from "@/lib/api/client";
import type { SessionOut } from "@/lib/api/types";
import { ME_QUERY_KEY, safeNextPath } from "@/lib/session";

const schema = z.object({
  email: z.string().trim().email("Enter a valid email address."),
  password: z.string().min(1, "Enter your password."),
});
type Values = z.infer<typeof schema>;

export function LoginForm() {
  const router = useRouter();
  const params = useSearchParams();
  const queryClient = useQueryClient();
  const [formError, setFormError] = useState<string | null>(null);
  const { register, handleSubmit, formState } = useForm<Values>({ resolver: zodResolver(schema) });

  const onSubmit = handleSubmit(async (values) => {
    setFormError(null);
    try {
      const session = await api<SessionOut>("/auth/login", { method: "POST", body: values });
      queryClient.setQueryData(ME_QUERY_KEY, {
        user: session.user,
        organization: session.organization,
        permissions: session.permissions,
      });
      router.replace(safeNextPath(params.get("next")));
    } catch (err) {
      setFormError(err instanceof ApiError ? err.message : "Sign-in failed. Try again.");
    }
  });

  return (
    <>
      <h1 className="text-xl font-semibold">Sign in</h1>
      <p className="mt-1 text-sm text-ink-muted">Use the email your administrator registered for you.</p>
      {params.get("expired") && (
        <Alert tone="info" className="mt-5">
          Your session ended. Sign in again to continue.
        </Alert>
      )}
      {params.get("reset") && (
        <Alert tone="success" className="mt-5">
          Password changed. Sign in with your new password.
        </Alert>
      )}
      {formError && (
        <Alert tone="danger" className="mt-5">
          {formError}
        </Alert>
      )}
      <form onSubmit={onSubmit} className="mt-6 grid gap-4" noValidate>
        <Field id="email" label="Email" error={formState.errors.email?.message}>
          <Input type="email" autoComplete="email" autoFocus {...register("email")} />
        </Field>
        <Field id="password" label="Password" error={formState.errors.password?.message}>
          <Input type="password" autoComplete="current-password" {...register("password")} />
        </Field>
        <div className="-mt-1 text-right text-sm">
          <Link href="/forgot-password" className="text-indigo hover:underline">
            Forgot password?
          </Link>
        </div>
        <Button type="submit" size="lg" loading={formState.isSubmitting}>
          Sign in
        </Button>
      </form>
      <p className="mt-6 border-t border-line pt-5 text-sm text-ink-muted">
        New to StockMind?{" "}
        <Link href="/register" className="font-medium text-indigo hover:underline">
          Create an organisation
        </Link>
      </p>
    </>
  );
}
