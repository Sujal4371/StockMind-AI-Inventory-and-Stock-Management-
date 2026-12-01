import type { Metadata } from "next";

import { RequisitionView } from "./view";

export const metadata: Metadata = { title: "Requisition · Procurement" };

export default function Page() {
  return <RequisitionView />;
}
