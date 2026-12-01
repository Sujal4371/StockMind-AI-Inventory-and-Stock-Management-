import type { Metadata } from "next";

import { PurchaseOrdersView } from "./view";

export const metadata: Metadata = { title: "Purchase orders · Procurement" };

export default function Page() {
  return <PurchaseOrdersView />;
}
