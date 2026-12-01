import type { Metadata } from "next";

import { ImportView } from "./view";

export const metadata: Metadata = { title: "Import and export · Inventory" };

export default function Page() {
  return <ImportView />;
}
