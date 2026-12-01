import type { Metadata } from "next";

import { SimulatorView } from "./view";

export const metadata: Metadata = {
  title: "Digital Twin Simulator — StockMind AI",
  description: "Discrete-time what-if simulation of stock, supplier delays, and production constraints.",
};

export default function SimulatorPage() {
  return <SimulatorView />;
}
