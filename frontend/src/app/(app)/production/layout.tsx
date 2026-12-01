import { PageHeader } from "@/components/page-header";
import { SectionNav } from "@/components/section-nav";

const TABS = [
  { href: "/production", label: "Production orders", exact: true, also: ["/production/orders"] },
  { href: "/production/boms", label: "Bills of materials" },
  { href: "/production/lines", label: "Lines & calendar" },
];

export default function ProductionLayout({ children }: { children: React.ReactNode }) {
  return (
    <>
      <PageHeader
        title="Production"
        description="Bills of materials and production orders, linked to the stock they reserve and consume."
      />
      <SectionNav label="Production" tabs={TABS} />
      {children}
    </>
  );
}
