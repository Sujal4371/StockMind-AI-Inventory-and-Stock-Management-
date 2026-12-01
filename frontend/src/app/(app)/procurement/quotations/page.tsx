import type { Metadata } from "next";

import { QuotationsView } from "./view";

export const metadata: Metadata = { title: "Quotations · Procurement" };

export default function Page() {
  return <QuotationsView />;
}
