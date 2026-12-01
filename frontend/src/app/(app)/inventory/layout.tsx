import { PageHeader } from "@/components/page-header";
import { SectionNav } from "@/components/section-nav";

const TABS = [
  { href: "/inventory", label: "Stock", exact: true },
  { href: "/inventory/movements", label: "Movements" },
  { href: "/inventory/items", label: "Items" },
  { href: "/inventory/warehouses", label: "Warehouses" },
  { href: "/inventory/alerts", label: "Alerts" },
  { href: "/inventory/import", label: "Import & export", permission: "items.write" },
];

export default function InventoryLayout({ children }: { children: React.ReactNode }) {
  return (
    <>
      <PageHeader
        title="Inventory"
        description="Stock by warehouse, every movement in the ledger, and the alerts it raises."
      />
      <SectionNav label="Inventory" tabs={TABS} />
      {children}
    </>
  );
}
