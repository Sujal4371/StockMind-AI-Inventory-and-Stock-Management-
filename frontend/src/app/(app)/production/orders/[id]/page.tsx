import type { Metadata } from "next";

import { ProductionOrderView } from "./view";

export const metadata: Metadata = { title: "Production order · Production" };

export default function Page() {
  return <ProductionOrderView />;
}
