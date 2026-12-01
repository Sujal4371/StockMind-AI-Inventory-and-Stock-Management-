import type { Metadata } from "next";

import { BomsView } from "./view";

export const metadata: Metadata = { title: "Bills of materials · Production" };

export default function Page() {
  return <BomsView />;
}
