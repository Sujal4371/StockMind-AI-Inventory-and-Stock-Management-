"use client";

import { useQuery } from "@tanstack/react-query";
import * as React from "react";

import { Select } from "@/components/ui/form";
import { api } from "@/lib/api/client";
import type {
  ItemOut,
  ItemType,
  Page,
  ProductionLineOut,
  SupplierOut,
  UomOut,
  WarehouseOut,
} from "@/lib/api/types";

type SelectProps = Omit<React.SelectHTMLAttributes<HTMLSelectElement>, "onChange" | "value"> & {
  value: string;
  onChange: (value: string) => void;
  placeholder?: string;
};

export function useItems(types?: ItemType[]) {
  const params = new URLSearchParams({ page_size: "100", is_active: "true" });
  types?.forEach((t) => params.append("item_type", t));
  return useQuery({
    queryKey: ["items", "picker", types ?? []],
    queryFn: () => api<Page<ItemOut>>(`/items?${params}`),
    staleTime: 30_000,
  });
}

export function useWarehouses(includeInactive = false) {
  return useQuery({
    queryKey: ["warehouses", "all", includeInactive],
    queryFn: () =>
      api<Page<WarehouseOut>>(`/warehouses?page_size=100${includeInactive ? "" : "&is_active=true"}`),
    staleTime: 60_000,
  });
}

export function useSuppliers() {
  return useQuery({
    queryKey: ["suppliers", "picker"],
    queryFn: () => api<Page<SupplierOut>>("/suppliers?page_size=100"),
    staleTime: 60_000,
  });
}

export function useLines() {
  return useQuery({
    queryKey: ["production-lines"],
    queryFn: () => api<ProductionLineOut[]>("/production/lines"),
    staleTime: 60_000,
  });
}

export function useUoms() {
  return useQuery({ queryKey: ["uoms"], queryFn: () => api<UomOut[]>("/uoms"), staleTime: 300_000 });
}

/** Active items, optionally limited to some types ("SKU — name (unit)"). */
export const ItemSelect = React.forwardRef<HTMLSelectElement, SelectProps & { types?: ItemType[] }>(
  ({ value, onChange, types, placeholder = "Choose an item", ...props }, ref) => {
    const items = useItems(types);
    return (
      <Select ref={ref} value={value} onChange={(e) => onChange(e.target.value)} {...props}>
        <option value="">{items.isPending ? "Loading items…" : placeholder}</option>
        {items.data?.items.map((i) => (
          <option key={i.id} value={i.id}>
            {i.sku} — {i.name} ({i.base_uom.code})
          </option>
        ))}
      </Select>
    );
  },
);
ItemSelect.displayName = "ItemSelect";

export const WarehouseSelect = React.forwardRef<HTMLSelectElement, SelectProps>(
  ({ value, onChange, placeholder = "Choose a warehouse", ...props }, ref) => {
    const whs = useWarehouses();
    return (
      <Select ref={ref} value={value} onChange={(e) => onChange(e.target.value)} {...props}>
        <option value="">{whs.isPending ? "Loading…" : placeholder}</option>
        {whs.data?.items.map((w) => (
          <option key={w.id} value={w.id}>
            {w.code} — {w.name}
          </option>
        ))}
      </Select>
    );
  },
);
WarehouseSelect.displayName = "WarehouseSelect";

export const SupplierSelect = React.forwardRef<HTMLSelectElement, SelectProps>(
  ({ value, onChange, placeholder = "Choose a supplier", ...props }, ref) => {
    const sups = useSuppliers();
    return (
      <Select ref={ref} value={value} onChange={(e) => onChange(e.target.value)} {...props}>
        <option value="">{sups.isPending ? "Loading…" : placeholder}</option>
        {sups.data?.items.map((s) => (
          <option key={s.id} value={s.id}>
            {s.code} — {s.name}
          </option>
        ))}
      </Select>
    );
  },
);
SupplierSelect.displayName = "SupplierSelect";

export const LineSelect = React.forwardRef<HTMLSelectElement, SelectProps>(
  ({ value, onChange, placeholder = "Choose a production line", ...props }, ref) => {
    const lines = useLines();
    return (
      <Select ref={ref} value={value} onChange={(e) => onChange(e.target.value)} {...props}>
        <option value="">{lines.isPending ? "Loading…" : placeholder}</option>
        {lines.data?.map((l) => (
          <option key={l.id} value={l.id}>
            {l.code} — {l.name}
          </option>
        ))}
      </Select>
    );
  },
);
LineSelect.displayName = "LineSelect";
