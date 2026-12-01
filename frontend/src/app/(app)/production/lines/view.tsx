"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, Trash2 } from "lucide-react";
import { useState } from "react";

import { SourceBadge } from "@/components/domain/badges";
import { LineSelect } from "@/components/domain/pickers";
import { QueryState } from "@/components/domain/states";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Alert, Badge, Panel } from "@/components/ui/feedback";
import { Field, Input } from "@/components/ui/form";
import { Table, Td, Th } from "@/components/ui/table";
import { api } from "@/lib/api/client";
import type { HolidayOut, ProductionLineOut } from "@/lib/api/types";
import { formatQty, isValidQty, todayISO } from "@/lib/format";
import { hasPermission, useSession } from "@/lib/session";
import { formatDate } from "@/lib/utils";

const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

function LineDialog({ line, onOpenChange }: { line?: ProductionLineOut; onOpenChange: (v: boolean) => void }) {
  const queryClient = useQueryClient();
  const [code, setCode] = useState(line?.code ?? "");
  const [name, setName] = useState(line?.name ?? "");
  const [capacity, setCapacity] = useState(line?.capacity_units_per_day ?? "");
  const [days, setDays] = useState<number[]>(line?.working_days ?? [1, 2, 3, 4, 5, 6]);
  const [active, setActive] = useState(line?.is_active ?? true);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!line && !/^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$/.test(code.trim())) return setError("Code: 1–32 letters, digits, '_' or '-'.");
    if (!name.trim()) return setError("Enter a name.");
    if (!isValidQty(capacity)) return setError("Capacity per day must be above zero.");
    if (days.length === 0) return setError("Pick at least one working day.");
    setBusy(true);
    setError(null);
    try {
      if (line) {
        await api(`/production/lines/${line.id}`, {
          method: "PATCH",
          body: { version: line.version, name: name.trim(), capacity_units_per_day: capacity, working_days: days, is_active: active },
        });
      } else {
        await api("/production/lines", {
          method: "POST",
          body: { code: code.trim(), name: name.trim(), capacity_units_per_day: capacity, working_days: days },
        });
      }
      await queryClient.invalidateQueries({ queryKey: ["production-lines"] });
      onOpenChange(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "The line couldn't be saved.");
    } finally {
      setBusy(false);
    }
  }
  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent title={line ? `Edit ${line.code}` : "New production line"} description="Capacity is in the unit of what the line makes (metres, pieces…) per working day.">
        <form onSubmit={submit} className="grid gap-4" noValidate>
          {error && <Alert tone="danger">{error}</Alert>}
          <div className="grid gap-4 sm:grid-cols-[8rem_minmax(0,1fr)]">
            <Field id="line-code" label="Code">
              <Input value={code} disabled={Boolean(line)} onChange={(e) => setCode(e.target.value)} />
            </Field>
            <Field id="line-name" label="Name">
              <Input value={name} onChange={(e) => setName(e.target.value)} />
            </Field>
          </div>
          <Field id="line-cap" label="Capacity per day">
            <Input inputMode="decimal" value={capacity} onChange={(e) => setCapacity(e.target.value)} />
          </Field>
          <fieldset className="grid gap-2">
            <legend className="text-sm font-medium">Working days</legend>
            <div className="flex flex-wrap gap-3">
              {DAYS.map((d, n) => (
                <label key={d} className="flex items-center gap-1.5 text-sm">
                  <input
                    type="checkbox"
                    checked={days.includes(n + 1)}
                    onChange={(e) => setDays((ds) => (e.target.checked ? [...ds, n + 1].sort() : ds.filter((x) => x !== n + 1)))}
                  />
                  {d}
                </label>
              ))}
            </div>
          </fieldset>
          {line && (
            <label className="flex items-center gap-2 text-sm">
              <input type="checkbox" checked={active} onChange={(e) => setActive(e.target.checked)} /> Active
            </label>
          )}
          <div className="flex justify-end gap-3">
            <Button type="button" variant="secondary" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" loading={busy}>
              Save line
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function HolidayDialog({ onOpenChange }: { onOpenChange: (v: boolean) => void }) {
  const queryClient = useQueryClient();
  const [date, setDate] = useState(todayISO());
  const [name, setName] = useState("");
  const [line, setLine] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!name.trim()) return setError("Name the holiday.");
    setBusy(true);
    setError(null);
    try {
      await api("/production/holidays", { method: "POST", body: { date, name: name.trim(), line_id: line || null } });
      await queryClient.invalidateQueries({ queryKey: ["holidays"] });
      onOpenChange(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "The holiday couldn't be added.");
    } finally {
      setBusy(false);
    }
  }
  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent title="Add a non-working day">
        <form onSubmit={submit} className="grid gap-4" noValidate>
          {error && <Alert tone="danger">{error}</Alert>}
          <div className="grid gap-4 sm:grid-cols-2">
            <Field id="hol-date" label="Date">
              <Input type="date" value={date} onChange={(e) => setDate(e.target.value)} />
            </Field>
            <Field id="hol-name" label="Name">
              <Input value={name} onChange={(e) => setName(e.target.value)} />
            </Field>
          </div>
          <Field id="hol-line" label="Applies to">
            <LineSelect value={line} onChange={setLine} placeholder="Every line" />
          </Field>
          <div className="flex justify-end gap-3">
            <Button type="button" variant="secondary" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" loading={busy}>
              Add
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

export function LinesView() {
  const { data: me } = useSession();
  const queryClient = useQueryClient();
  const canWrite = hasPermission(me, "production.write");
  const [editing, setEditing] = useState<ProductionLineOut | "new" | null>(null);
  const [addingHoliday, setAddingHoliday] = useState(false);
  const lines = useQuery({
    queryKey: ["production-lines", "all"],
    queryFn: () => api<ProductionLineOut[]>("/production/lines?include_inactive=true"),
  });
  const holidays = useQuery({
    queryKey: ["holidays"],
    queryFn: () => api<HolidayOut[]>(`/production/holidays?from=${todayISO().slice(0, 4)}-01-01`),
  });
  const remove = useMutation({
    mutationFn: (h: HolidayOut) => api(`/production/holidays/${h.id}`, { method: "DELETE" }),
    onSettled: () => queryClient.invalidateQueries({ queryKey: ["holidays"] }),
  });
  const lineCode = new Map((lines.data ?? []).map((l) => [l.id, l.code]));

  return (
    <div className="grid items-start gap-6 lg:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)]">
      <Panel
        title="Production lines"
        actions={
          canWrite && (
            <Button size="sm" onClick={() => setEditing("new")}>
              <Plus aria-hidden /> Line
            </Button>
          )
        }
      >
        <QueryState query={lines} what="Lines" isEmpty={(d) => d.length === 0} empty="No production lines yet.">
          {(rows) => (
            <Table>
              <thead>
                <tr>
                  <Th>Line</Th>
                  <Th className="text-right">Capacity / day</Th>
                  <Th>Works</Th>
                  <Th>Status</Th>
                  {canWrite && <Th />}
                </tr>
              </thead>
              <tbody>
                {rows.map((l) => (
                  <tr key={l.id}>
                    <Td>
                      <span className="font-medium">{l.code}</span> <SourceBadge source={l.data_source} />
                      <p className="text-xs text-ink-muted">{l.name}</p>
                    </Td>
                    <Td className="tabular text-right">{formatQty(l.capacity_units_per_day)}</Td>
                    <Td className="text-ink-muted">{l.working_days.map((d) => DAYS[d - 1]).join(" ")}</Td>
                    <Td>{l.is_active ? <Badge tone="success">Active</Badge> : <Badge>Inactive</Badge>}</Td>
                    {canWrite && (
                      <Td className="text-right">
                        <Button size="sm" variant="ghost" onClick={() => setEditing(l)}>
                          Edit
                        </Button>
                      </Td>
                    )}
                  </tr>
                ))}
              </tbody>
            </Table>
          )}
        </QueryState>
      </Panel>
      <Panel
        title="Holidays"
        description="Days when lines don't work. Used by planning and the Digital Twin."
        actions={
          canWrite && (
            <Button size="sm" variant="secondary" onClick={() => setAddingHoliday(true)}>
              <Plus aria-hidden /> Day
            </Button>
          )
        }
      >
        <QueryState query={holidays} what="Holidays" isEmpty={(d) => d.length === 0} empty="No holidays this year." skeleton="h-24">
          {(rows) => (
            <ul className="divide-y divide-line text-sm">
              {rows.map((h) => (
                <li key={h.id} className="flex items-center justify-between gap-3 py-2">
                  <span>
                    <span className="tabular">{formatDate(h.date)}</span> · {h.name}
                    <span className="text-ink-muted"> · {h.line_id ? lineCode.get(h.line_id) ?? "one line" : "all lines"}</span>
                  </span>
                  {canWrite && (
                    <Button size="sm" variant="ghost" aria-label={`Remove ${h.name}`} onClick={() => remove.mutate(h)}>
                      <Trash2 aria-hidden />
                    </Button>
                  )}
                </li>
              ))}
            </ul>
          )}
        </QueryState>
      </Panel>
      {editing && <LineDialog line={editing === "new" ? undefined : editing} onOpenChange={(v) => !v && setEditing(null)} />}
      {addingHoliday && <HolidayDialog onOpenChange={setAddingHoliday} />}
    </div>
  );
}
