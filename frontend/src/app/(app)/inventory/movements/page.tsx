import type { Metadata } from "next";

import { MovementsView } from "./view";

export const metadata: Metadata = { title: "Movements · Inventory" };

export default function Page() {
  return <MovementsView />;
}
