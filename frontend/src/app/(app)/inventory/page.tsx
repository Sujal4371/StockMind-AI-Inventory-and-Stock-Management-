import type { Metadata } from "next";

import { StockView } from "./stock-view";

export const metadata: Metadata = { title: "Inventory" };

export default function Page() {
  return <StockView />;
}
