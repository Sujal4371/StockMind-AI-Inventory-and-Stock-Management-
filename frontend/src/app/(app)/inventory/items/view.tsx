"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { FolderPlus, Plus } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { useForm } from "react-hook-form";
import { z } from "zod";

import { SourceBadge } from "@/components/domain/badges";
import { useUoms } from "@/components/domain/pickers";
import { QueryState } from "@/components/domain/states";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Alert, Badge, Panel } from "@/components/ui/feedback";
import { Field, Input, Select } from "@/components/ui/form";
import { Pagination, Table, Td, Th } from "@/components/ui/table";
import { api, ApiError } from "@/lib/api/client";
import { ITEM_TYPE_LABELS, type CategoryOut, type ItemOut, type ItemType, type Page } from "@/lib/api/types";
import { hasPermission, useSession } from "@/lib/session";
import { formatINR } from "@/lib/utils";

const TYPES = Object.keys(ITEM_TYPE_LABELS) as ItemType[];

export function useCategories() {
  return useQuery({ queryKey: ["categories"], queryFn: () => api<CategoryOut[]>("/categories"), staleTime: 60_000 });
}

const itemSchema = z.object({
  sku: z
    .string()
    .trim()
    .min(1, "Enter a SKU.")
    .max(64)
    .regex(/^[A-Za-z0-9][A-Za-z0-9._/-]*$/, "Letters, digits, '.', '_', '/' or '-'."),
  name: z.string().trim().min(1, "Enter a name.").max(255),
  item_type: z.enum(TYPES as [ItemType, ...ItemType[]]),
  category_id: z.string(),
  base_uom_id: z.string().min(1, "Choose the unit stock is counted in."),
  standard_cost: z.string().trim().regex(/^\d+(\.\d{1,4})?$/, "A price in INR, up to 4 decimals."),
  description: z.string().max(2000),
});
type ItemValues = z.infer<typeof itemSchema>;

function NewItemDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (v: boolean) => void }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const uoms = useUoms();
  const categories = useCategories();
  const [formError, setFormError] = useState<string | null>(null);
  const { register, handleSubmit, formState, setError } = useForm<ItemValues>({
    resolver: zodResolver(itemSchema),
    defaultValues: { item_type: "raw_material", category_id: "", standard_cost: "0", description: "" },
  });
  const onSubmit = handleSubmit(async (v) => {
    setFormError(null);
    try {
      const item = await api<ItemOut>("/items", {
        method: "POST",
        body: { ...v, category_id: v.category_id || null, description: v.description || null },
      });
      await queryClient.invalidateQueries({ queryKey: ["items"] });
      onOpenChange(false);
      router.push(`/inventory/items/${item.id}`);
    } catch (err) {
      if (err instanceof ApiError && err.code === "DUPLICATE_SKU") setError("sku", { message: err.message });
      else setFormError(err instanceof Error ? err.message : "The item couldn't be created.");
    }
  });
  const e = formState.errors;
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent title="New item" description="A material, part or product. Stock is always counted in its base unit." className="max-h-[92vh] overflow-y-auto">
        <form onSubmit={onSubmit} className="grid gap-4" noValidate>
          {formError && <Alert tone="danger">{formError}</Alert>}
          <div className="grid gap-4 sm:grid-cols-2">
            <Field id="item-sku" label="SKU" hint="Stored in capitals" error={e.sku?.message}>
              <Input autoComplete="off" {...register("sku")} />
            </Field>
            <Field id="item-type" label="Type" error={e.item_type?.message}>
              <Select {...register("item_type")}>
                {TYPES.map((t) => (
                  <option key={t} value={t}>
                    {ITEM_TYPE_LABELS[t]}
                  </option>
                ))}
              </Select>
            </Field>
          </div>
          <Field id="item-name" label="Name" error={e.name?.message}>
            <Input autoComplete="off" {...register("name")} />
          </Field>
          <div className="grid gap-4 sm:grid-cols-2">
            <Field id="item-uom" label="Base unit" error={e.base_uom_id?.message}>
              <Select {...register("base_uom_id")}>
                <option value="">Choose a unit</option>
                {uoms.data?.map((u) => (
                  <option key={u.id} value={u.id}>
                    {u.code} — {u.name}
                  </option>
                ))}
              </Select>
            </Field>
            <Field id="item-cost" label="Standard cost (₹ per base unit)" error={e.standard_cost?.message}>
              <Input inputMode="decimal" {...register("standard_cost")} />
            </Field>
          </div>
          <Field id="item-category" label="Category (optional)">
            <Select {...register("category_id")}>
              <option value="">No category</option>
              {categories.data?.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.path}
                </option>
              ))}
            </Select>
          </Field>
          <Field id="item-description" label="Description (optional)">
            <Input {...register("description")} />
          </Field>
          <div className="flex justify-end gap-3">
            <Button type="button" variant="secondary" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" loading={formState.isSubmitting}>
              Create item
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function NewCategoryDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (v: boolean) => void }) {
  const queryClient = useQueryClient();
  const categories = useCategories();
  const [name, setName] = useState("");
  const [parent, setParent] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!name.trim()) return setError("Enter a name.");
    setBusy(true);
    setError(null);
    try {
      await api("/categories", { method: "POST", body: { name: name.trim(), parent_id: parent || null } });
      await queryClient.invalidateQueries({ queryKey: ["categories"] });
      setName("");
      onOpenChange(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "The category couldn't be created.");
    } finally {
      setBusy(false);
    }
  }
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent title="New category" description="Categories nest up to three levels, e.g. Yarn / Cotton / Combed.">
        <form onSubmit={submit} className="grid gap-4" noValidate>
          {error && <Alert tone="danger">{error}</Alert>}
          <Field id="cat-name" label="Name">
            <Input value={name} onChange={(e) => setName(e.target.value)} />
          </Field>
          <Field id="cat-parent" label="Inside (optional)">
            <Select value={parent} onChange={(e) => setParent(e.target.value)}>
              <option value="">Top level</option>
              {categories.data
                ?.filter((c) => c.depth < 3)
                .map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.path}
                  </option>
                ))}
            </Select>
          </Field>
          <div className="flex justify-end gap-3">
            <Button type="button" variant="secondary" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" loading={busy}>
              Create category
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

export function ItemsView() {
  const { data: me } = useSession();
  const canWrite = hasPermission(me, "items.write");
  const categories = useCategories();
  const [page, setPage] = useState(1);
  const [q, setQ] = useState("");
  const [type, setType] = useState<ItemType | "">("");
  const [category, setCategory] = useState("");
  const [active, setActive] = useState<"true" | "false" | "">("true");
  const [creating, setCreating] = useState(false);
  const [creatingCategory, setCreatingCategory] = useState(false);

  const params = new URLSearchParams({ page: String(page), page_size: "25" });
  if (q) params.set("q", q);
  if (type) params.set("item_type", type);
  if (category) params.set("category_id", category);
  if (active) params.set("is_active", active);
  const items = useQuery({
    queryKey: ["items", params.toString()],
    queryFn: () => api<Page<ItemOut>>(`/items?${params}`),
    placeholderData: keepPreviousData,
  });
  const reset = <T,>(set: (v: T) => void) => (v: T) => {
    set(v);
    setPage(1);
  };

  return (
    <Panel
      title="Items"
      description="Raw materials, packaging, consumables, semi-finished and finished goods."
      actions={
        canWrite && (
          <div className="flex gap-2">
            <Button variant="secondary" onClick={() => setCreatingCategory(true)}>
              <FolderPlus aria-hidden /> Category
            </Button>
            <Button onClick={() => setCreating(true)}>
              <Plus aria-hidden /> New item
            </Button>
          </div>
        )
      }
    >
      <div className="mb-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <Input type="search" placeholder="Search SKU or name" aria-label="Search items" value={q} onChange={(e) => reset(setQ)(e.target.value)} />
        <Select aria-label="Item type" value={type} onChange={(e) => reset(setType)(e.target.value as ItemType | "")}>
          <option value="">All types</option>
          {TYPES.map((t) => (
            <option key={t} value={t}>
              {ITEM_TYPE_LABELS[t]}
            </option>
          ))}
        </Select>
        <Select aria-label="Category" value={category} onChange={(e) => reset(setCategory)(e.target.value)}>
          <option value="">All categories</option>
          {categories.data?.map((c) => (
            <option key={c.id} value={c.id}>
              {c.path}
            </option>
          ))}
        </Select>
        <Select aria-label="Active" value={active} onChange={(e) => reset(setActive)(e.target.value as "true" | "false" | "")}>
          <option value="true">Active items</option>
          <option value="false">Inactive items</option>
          <option value="">Active and inactive</option>
        </Select>
      </div>
      <QueryState
        query={items}
        what="Items"
        isEmpty={(d) => d.items.length === 0}
        empty={q || type || category ? "No items match these filters." : "No items yet. Create one, or import a CSV."}
      >
        {(data) => (
          <>
            <Table>
              <thead>
                <tr>
                  <Th>SKU</Th>
                  <Th>Name</Th>
                  <Th>Type</Th>
                  <Th>Category</Th>
                  <Th>Unit</Th>
                  <Th className="text-right">Standard cost</Th>
                  <Th>Status</Th>
                </tr>
              </thead>
              <tbody>
                {data.items.map((i) => (
                  <tr key={i.id}>
                    <Td>
                      <Link href={`/inventory/items/${i.id}`} className="font-medium text-indigo hover:underline">
                        {i.sku}
                      </Link>
                    </Td>
                    <Td>
                      <span className="mr-2">{i.name}</span>
                      <SourceBadge source={i.data_source} />
                    </Td>
                    <Td>{ITEM_TYPE_LABELS[i.item_type]}</Td>
                    <Td className="text-ink-muted">{i.category_path ?? "—"}</Td>
                    <Td>{i.base_uom.code}</Td>
                    <Td className="tabular text-right">{formatINR(i.standard_cost)}</Td>
                    <Td>{i.is_active ? <Badge tone="success">Active</Badge> : <Badge>Inactive</Badge>}</Td>
                  </tr>
                ))}
              </tbody>
            </Table>
            <Pagination page={data.page} pages={data.pages} total={data.total} onPage={setPage} noun="item" />
          </>
        )}
      </QueryState>
      {creating && <NewItemDialog open onOpenChange={setCreating} />}
      {creatingCategory && <NewCategoryDialog open onOpenChange={setCreatingCategory} />}
    </Panel>
  );
}
