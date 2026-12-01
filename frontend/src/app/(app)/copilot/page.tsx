import type { Metadata } from "next";

import { UpcomingModule } from "@/components/upcoming-module";

export const metadata: Metadata = { title: "AI copilot" };

export default function Page() {
  return <UpcomingModule href="/copilot" />;
}
