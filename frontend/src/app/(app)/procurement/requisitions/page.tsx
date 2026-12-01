import type { Metadata } from "next";

import { RequisitionsView } from "./view";

export const metadata: Metadata = { title: "Requisitions · Procurement" };

export default function Page() {
  return <RequisitionsView />;
}
