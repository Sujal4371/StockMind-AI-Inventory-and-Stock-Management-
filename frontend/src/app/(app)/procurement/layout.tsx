import { PageHeader } from "@/components/page-header";
import { SectionNav } from "@/components/section-nav";

const TABS = [
  { href: "/procurement", label: "Purchase orders", exact: true, also: ["/procurement/purchase-orders"] },
  { href: "/procurement/requisitions", label: "Requisitions" },
  { href: "/procurement/quotations", label: "Quotations", permission: "suppliers.read" },
  { href: "/procurement/receipts", label: "Goods receipts" },
];

export default function ProcurementLayout({ children }: { children: React.ReactNode }) {
  return (
    <>
      <PageHeader
        title="Procurement"
        description="From requisition to goods receipt. Approvals follow your policies; StockMind records orders but never sends them."
      />
      <SectionNav label="Procurement" tabs={TABS} />
      {children}
    </>
  );
}
