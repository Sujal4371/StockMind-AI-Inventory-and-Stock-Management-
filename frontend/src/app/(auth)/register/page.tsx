"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { useForm } from "react-hook-form";
import { z } from "zod";

import { Button } from "@/components/ui/button";
import { Alert } from "@/components/ui/feedback";
import { Field, Input } from "@/components/ui/form";
import { api, ApiError } from "@/lib/api/client";
import type { SessionOut } from "@/lib/api/types";
import { ME_QUERY_KEY } from "@/lib/session";

const schema = z
  .object({
    organization: z.string().trim().min(2, "Enter your company's name."),
    industry: z.string().trim().max(100).optional(),
    full_name: z.string().trim().min(2, "Enter your full name."),
    email: z.string().trim().email("Enter a valid email address."),
    password: z.string().min(10, "Use at least 10 characters.").max(128),
    confirm: z.string(),
  })
  .refine((v) => v.password === v.confirm, { path: ["confirm"], message: "Passwords don't match." });
type Values = z.infer<typeof schema>;

export default function RegisterPage() {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [formError, setFormError] = useState<string | null>(null);
  const { register, handleSubmit, formState, setError } = useForm<Values>({
    resolver: zodResolver(schema),
    defaultValues: { industry: "Textile manufacturing" },
  });

  const onSubmit = handleSubmit(async (v) => {
    setFormError(null);
    try {
      const session = await api<SessionOut>("/auth/register", {
        method: "POST",
        body: {
          organization: { name: v.organization, industry: v.industry || null },
          full_name: v.full_name,
          email: v.email,
          password: v.password,
        },
      });
      queryClient.setQueryData(ME_QUERY_KEY, {
        user: session.user,
        organization: session.organization,
        permissions: session.permissions,
      });
      router.replace("/dashboard");
    } catch (err) {
      if (err instanceof ApiError && err.code === "EMAIL_EXISTS") {
        setError("email", { message: "An account with this email already exists. Sign in instead." });
      } else if (err instanceof ApiError && err.code === "WEAK_PASSWORD") {
        setError("password", { message: err.message });
      } else {
        setFormError(err instanceof ApiError ? err.message : "Registration failed. Try again.");
      }
    }
  });

  const e = formState.errors;
  return (
    <>
      <h1 className="text-xl font-semibold">Create an organisation</h1>
      <p className="mt-1 text-sm text-ink-muted">
        You’ll be its administrator and can add your team afterwards.
      </p>
      {formError && (
        <Alert tone="danger" className="mt-5">
          {formError}
        </Alert>
      )}
      <form onSubmit={onSubmit} className="mt-6 grid gap-4" noValidate>
        <Field id="organization" label="Company name" error={e.organization?.message}>
          <Input autoComplete="organization" autoFocus {...register("organization")} />
        </Field>
        <Field id="industry" label="Industry" hint="Optional" error={e.industry?.message}>
          <Input {...register("industry")} />
        </Field>
        <Field id="full_name" label="Your name" error={e.full_name?.message}>
          <Input autoComplete="name" {...register("full_name")} />
        </Field>
        <Field id="email" label="Work email" error={e.email?.message}>
          <Input type="email" autoComplete="email" {...register("email")} />
        </Field>
        <Field
          id="password"
          label="Password"
          hint="At least 10 characters. Avoid common passwords and your email name."
          error={e.password?.message}
        >
          <Input type="password" autoComplete="new-password" {...register("password")} />
        </Field>
        <Field id="confirm" label="Confirm password" error={e.confirm?.message}>
          <Input type="password" autoComplete="new-password" {...register("confirm")} />
        </Field>
        <Button type="submit" size="lg" loading={formState.isSubmitting}>
          Create organisation
        </Button>
      </form>
      <p className="mt-6 border-t border-line pt-5 text-sm text-ink-muted">
        Already registered?{" "}
        <Link href="/login" className="font-medium text-indigo hover:underline">
          Sign in
        </Link>
      </p>
    </>
  );
}
