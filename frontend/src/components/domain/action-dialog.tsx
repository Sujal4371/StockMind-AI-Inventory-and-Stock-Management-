"use client";

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Alert } from "@/components/ui/feedback";
import { Field } from "@/components/ui/form";

/**
 * Confirm an action, optionally with a comment (required for rejections, cancellations
 * and short closes). The server is the authority: its error is shown as-is.
 */
export function ActionDialog({
  open,
  onOpenChange,
  title,
  description,
  confirmLabel,
  comment = "none",
  commentLabel = "Comment",
  danger,
  onConfirm,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description?: string;
  confirmLabel: string;
  comment?: "none" | "optional" | "required";
  commentLabel?: string;
  danger?: boolean;
  onConfirm: (comment: string | undefined) => Promise<unknown>;
}) {
  const [text, setText] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const missing = comment === "required" && !text.trim();

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (missing) {
      setError(`${commentLabel} is required.`);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await onConfirm(text.trim() || undefined);
      setText("");
      onOpenChange(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "That didn't work.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(v) => {
        if (!v) setError(null);
        onOpenChange(v);
      }}
    >
      <DialogContent title={title} description={description}>
        <form onSubmit={submit} className="grid gap-4" noValidate>
          {error && <Alert tone="danger">{error}</Alert>}
          {comment !== "none" && (
            <Field id="action-comment" label={comment === "required" ? commentLabel : `${commentLabel} (optional)`}>
              <textarea
                className="min-h-24 w-full rounded-md border border-line-strong bg-surface px-3 py-2 text-base focus-visible:border-focus focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus/25"
                value={text}
                maxLength={500}
                onChange={(e) => setText(e.target.value)}
              />
            </Field>
          )}
          <div className="flex justify-end gap-3">
            <Button type="button" variant="secondary" onClick={() => onOpenChange(false)}>
              Back
            </Button>
            <Button type="submit" variant={danger ? "danger" : "primary"} loading={busy}>
              {confirmLabel}
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}
