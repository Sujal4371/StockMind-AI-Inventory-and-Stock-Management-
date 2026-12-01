import type { Metadata } from "next";

import { SupplierDetailView } from "./view";

export const metadata: Metadata = { title: "Supplier" };

export default function Page() {
  return <SupplierDetailView />;
}
