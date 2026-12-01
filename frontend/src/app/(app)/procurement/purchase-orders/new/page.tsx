import type { Metadata } from "next";

import { NewPurchaseOrderView } from "./view";

export const metadata: Metadata = { title: "New purchase order · Procurement" };

export default function Page() {
  return <NewPurchaseOrderView />;
}
