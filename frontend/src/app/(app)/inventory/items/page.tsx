import type { Metadata } from "next";

import { ItemsView } from "./view";

export const metadata: Metadata = { title: "Items · Inventory" };

export default function Page() {
  return <ItemsView />;
}
