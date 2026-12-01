import type { Metadata } from "next";

import { WarehousesView } from "./view";

export const metadata: Metadata = { title: "Warehouses · Inventory" };

export default function Page() {
  return <WarehousesView />;
}
