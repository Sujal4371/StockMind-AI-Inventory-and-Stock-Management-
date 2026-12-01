import type { Metadata } from "next";

import { ProductionOrdersView } from "./view";

export const metadata: Metadata = { title: "Production orders · Production" };

export default function Page() {
  return <ProductionOrdersView />;
}
