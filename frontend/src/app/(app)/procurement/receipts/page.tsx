import type { Metadata } from "next";

import { ReceiptsView } from "./view";

export const metadata: Metadata = { title: "Goods receipts · Procurement" };

export default function Page() {
  return <ReceiptsView />;
}
