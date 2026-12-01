import type { Metadata } from "next";

import { AlertsView } from "./view";

export const metadata: Metadata = { title: "Alerts · Inventory" };

export default function Page() {
  return <AlertsView />;
}
