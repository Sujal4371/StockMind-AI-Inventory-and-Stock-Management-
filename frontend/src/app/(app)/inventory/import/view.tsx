"use client";

import { useQueryClient } from "@tanstack/react-query";
import { Download, FileUp } from "lucide-react";
import { useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { Alert, Panel } from "@/components/ui/feedback";
import { Table, Td, Th } from "@/components/ui/table";
import { api, ApiError } from "@/lib/api/client";
import type { ImportResult } from "@/lib/api/types";
import { hasPermission, useSession } from "@/lib/session";

const TEMPLATE =
  "sku,name,item_type,base_uom,category,standard_cost,description,is_active,warehouse,reorder_level,safety_stock,max_stock,reorder_qty,opening_qty\n" +
  "YRN-30S,Cotton yarn 30s combed,raw_material,kg,Yarn / Cotton,265,,true,MAIN,450,150,1200,500,800\n";

type Errors = ImportResult["errors"];

export function ImportView() {
  const { data: me } = useSession();
  const queryClient = useQueryClient();
  const canImport = hasPermission(me, "items.write");
  const canOpen = hasPermission(me, "stock.adjust");
  const input = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [preview, setPreview] = useState<ImportResult | null>(null);
  const [errors, setErrors] = useState<Errors>([]);
  const [message, setMessage] = useState<{ tone: "danger" | "success"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  async function send(dryRun: boolean) {
    if (!file) return;
    setBusy(true);
    setMessage(null);
    const form = new FormData();
    form.append("file", file);
    try {
      const result = await api<ImportResult>(`/items/import?dry_run=${dryRun}`, { method: "POST", body: form });
      setErrors(result.errors);
      if (dryRun) setPreview(result);
      else {
        setPreview(null);
        setFile(null);
        if (input.current) input.current.value = "";
        setMessage({
          tone: "success",
          text: `Imported: ${result.items_created} new and ${result.items_updated} updated items, ${result.policies_set} stock policies, ${result.opening_balances} opening balances.`,
        });
        for (const key of ["items", "balances", "inventory-dashboard", "categories"]) {
          void queryClient.invalidateQueries({ queryKey: [key] });
        }
      }
    } catch (err) {
      if (err instanceof ApiError && Array.isArray(err.params.errors)) setErrors(err.params.errors as Errors);
      setMessage({ tone: "danger", text: err instanceof Error ? err.message : "The file couldn't be processed." });
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="grid items-start gap-6 lg:grid-cols-[minmax(0,1fr)_20rem]">
      <Panel
        title="Import items from CSV"
        description="Items, stock policies and opening stock in one file, at most 2 MB and 5,000 rows. Every row is checked first; if any row is wrong, nothing is imported."
      >
        {!canImport ? (
          <Alert tone="info">Your role can export data but not import it.</Alert>
        ) : (
          <div className="grid gap-4">
            <div className="flex flex-wrap items-center gap-3">
              <input
                ref={input}
                type="file"
                accept=".csv,text/csv"
                aria-label="CSV file"
                className="text-sm file:mr-3 file:rounded-md file:border file:border-line-strong file:bg-surface file:px-3 file:py-1.5 file:text-sm"
                onChange={(e) => {
                  setFile(e.target.files?.[0] ?? null);
                  setPreview(null);
                  setErrors([]);
                  setMessage(null);
                }}
              />
              <Button variant="secondary" disabled={!file} loading={busy && !preview} onClick={() => void send(true)}>
                Check file
              </Button>
              <Button disabled={!preview || preview.errors.length > 0} loading={busy && Boolean(preview)} onClick={() => void send(false)}>
                <FileUp aria-hidden /> Import
              </Button>
            </div>
            {!canOpen && <p className="text-sm text-ink-muted">Opening stock quantities need the stock-adjustment permission.</p>}
            {message && <Alert tone={message.tone}>{message.text}</Alert>}
            {preview && preview.errors.length === 0 && (
              <Alert tone="success" title="The file is valid">
                {preview.rows} rows: {preview.items_created} new items, {preview.items_updated} updates, {preview.policies_set} stock
                policies and {preview.opening_balances} opening balances. Nothing has been written yet.
              </Alert>
            )}
            {errors.length > 0 && (
              <>
                <Alert tone="danger" title={`${errors.length} problem${errors.length === 1 ? "" : "s"} found; nothing was imported`} />
                <Table>
                  <thead>
                    <tr>
                      <Th>Row</Th>
                      <Th>Column</Th>
                      <Th>Problem</Th>
                    </tr>
                  </thead>
                  <tbody>
                    {errors.map((e, n) => (
                      <tr key={n}>
                        <Td className="tabular">{e.row}</Td>
                        <Td>{e.column ?? "—"}</Td>
                        <Td>{e.message}</Td>
                      </tr>
                    ))}
                  </tbody>
                </Table>
              </>
            )}
          </div>
        )}
      </Panel>
      <Panel title="Downloads">
        <ul className="grid gap-2 text-sm">
          <li>
            <a className="inline-flex items-center gap-2 text-indigo hover:underline" href={`data:text/csv;charset=utf-8,${encodeURIComponent(TEMPLATE)}`} download="stockmind-items-template.csv">
              <Download className="size-4" aria-hidden /> Import template
            </a>
          </li>
          <li>
            <a className="inline-flex items-center gap-2 text-indigo hover:underline" href="/api/v1/items/export.csv">
              <Download className="size-4" aria-hidden /> All items
            </a>
          </li>
          <li>
            <a className="inline-flex items-center gap-2 text-indigo hover:underline" href="/api/v1/inventory/balances/export.csv">
              <Download className="size-4" aria-hidden /> Stock balances
            </a>
          </li>
          <li>
            <a className="inline-flex items-center gap-2 text-indigo hover:underline" href="/api/v1/inventory/transactions/export.csv">
              <Download className="size-4" aria-hidden /> Movement ledger
            </a>
          </li>
        </ul>
        <p className="mt-3 text-xs text-ink-muted">
          Exports open safely in Excel: cells that start with =, +, − or @ are prefixed so they can&apos;t run as formulas.
        </p>
      </Panel>
    </div>
  );
}
