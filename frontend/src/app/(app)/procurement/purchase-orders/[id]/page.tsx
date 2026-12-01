import type { Metadata } from "next";

import { PurchaseOrderView } from "./view";

export const metadata: Metadata = { title: "Purchase order · Procurement" };

export default function Page() {
  return <PurchaseOrderView />;
}
