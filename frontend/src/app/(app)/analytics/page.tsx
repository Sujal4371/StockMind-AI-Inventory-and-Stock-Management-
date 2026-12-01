import type { Metadata } from "next";

import { UpcomingModule } from "@/components/upcoming-module";

export const metadata: Metadata = { title: "Analytics & reports" };

export default function Page() {
  return <UpcomingModule href="/analytics" />;
}
