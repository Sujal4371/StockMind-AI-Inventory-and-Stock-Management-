import type { Metadata } from "next";

import { DemandForecastingView } from "./view";

export const metadata: Metadata = {
  title: "Demand forecasting · StockMind AI",
  description: "Weekly demand prediction with multi-model evaluation and prediction intervals.",
};

export default function Page() {
  return <DemandForecastingView />;
}
