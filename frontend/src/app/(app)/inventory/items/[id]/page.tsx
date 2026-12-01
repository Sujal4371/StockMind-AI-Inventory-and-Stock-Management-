import type { Metadata } from "next";

import { ItemDetailView } from "./view";

export const metadata: Metadata = { title: "Item · Inventory" };

export default function Page() {
  return <ItemDetailView />;
}
