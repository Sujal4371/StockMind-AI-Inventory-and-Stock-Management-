import type { Metadata } from "next";

import { LinesView } from "./view";

export const metadata: Metadata = { title: "Lines and calendar · Production" };

export default function Page() {
  return <LinesView />;
}
