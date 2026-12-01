"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import Link from "next/link";
import { useState } from "react";
import { useForm } from "react-hook-form";
import { z } from "zod";

import { Button } from "@/components/ui/button";
import { Alert } from "@/components/ui/feedback";
import { Field, Input } from "@/components/ui/form";
import { api, ApiError } from "@/lib/api/client";

const schema = z.object({ email: z.string().trim().email("Enter a valid email address.") });

export default function ForgotPasswordPage() {
  const [sent, setSent] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const { register, handleSubmit, formState } = useForm<z.infer<typeof schema>>({
    resolver: zodResolver(schema),
  });

  const onSubmit = handleSubmit(async (values) => {
    setFormError(null);
    try {
      await api("/auth/password-reset/request", { method: "POST", body: values });
      setSent(true);
    } catch (err) {
      setFormError(err instanceof ApiError ? err.message : "Request failed. Try again.");
    }
  });

  return (
    <>
      <h1 className="text-xl font-semibold">Reset your password</h1>
      {sent ? (
        <div className="mt-5 grid gap-4">
          <Alert tone="success" title="Reset link created">
            If an account exists for that email, a reset link is now valid for 30 minutes.
          </Alert>
          <Alert tone="warning" title="This installation doesn't send email">
            Ask your administrator for the link. In development it’s written to the API server log.
          </Alert>
          <Link href="/login" className="text-sm font-medium text-indigo hover:underline">
            Back to sign in
          </Link>
        </div>
      ) : (
        <>
          <p className="mt-1 text-sm text-ink-muted">Enter the email you sign in with.</p>
          {formError && (
            <Alert tone="danger" className="mt-5">
              {formError}
            </Alert>
          )}
          <form onSubmit={onSubmit} className="mt-6 grid gap-4" noValidate>
            <Field id="email" label="Email" error={formState.errors.email?.message}>
              <Input type="email" autoComplete="email" autoFocus {...register("email")} />
            </Field>
            <Button type="submit" size="lg" loading={formState.isSubmitting}>
              Create reset link
            </Button>
          </form>
          <p className="mt-6 border-t border-line pt-5 text-sm">
            <Link href="/login" className="font-medium text-indigo hover:underline">
              Back to sign in
            </Link>
          </p>
        </>
      )}
    </>
  );
}
