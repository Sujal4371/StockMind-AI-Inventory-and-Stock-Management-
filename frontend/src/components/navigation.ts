import {
  Bot,
  Boxes,
  ChartColumn,
  ChartLine,
  Factory,
  LayoutDashboard,
  Settings,
  ShoppingCart,
  Truck,
  Waypoints,
  type LucideIcon,
} from "lucide-react";

/** The phase currently delivered. Modules from later phases show where they stand. */
export const CURRENT_PHASE = 5;

export interface ModuleInfo {
  href: string;
  label: string;
  icon: LucideIcon;
  phase: number;
  permission?: string;
  summary: string;
  arriving: string[];
}

export const MODULES: ModuleInfo[] = [
  {
    href: "/dashboard",
    label: "Dashboard",
    icon: LayoutDashboard,
    phase: 2,
    summary: "Your organisation at a glance.",
    arriving: [],
  },
  {
    href: "/inventory",
    label: "Inventory",
    icon: Boxes,
    phase: 3,
    permission: "items.read",
    summary: "Raw materials, finished goods and every stock movement, kept exact by a transactional ledger.",
    arriving: [
      "Items, categories, units and per-item conversions",
      "Warehouses, reorder levels and safety stock",
      "Issues, transfers and adjustments with reasons",
      "Low-stock alerts and CSV import/export",
    ],
  },
  {
    href: "/suppliers",
    label: "Suppliers",
    icon: Truck,
    phase: 3,
    permission: "suppliers.read",
    summary: "Who supplies what, at what price, and how reliably they deliver.",
    arriving: [
      "Supplier catalogue with MOQ, lead time and capacity",
      "Quotations compared per base unit",
      "Delivery reliability from real receipts",
    ],
  },
  {
    href: "/procurement",
    label: "Procurement",
    icon: ShoppingCart,
    phase: 3,
    permission: "po.read",
    summary: "From requisition to goods receipt, with approvals that follow your policies.",
    arriving: [
      "Requisitions and purchase orders",
      "Approval thresholds and separation of duties",
      "Goods receipts with accepted and rejected quantities",
    ],
  },
  {
    href: "/forecasting",
    label: "Demand forecasting",
    icon: ChartLine,
    phase: 4,
    permission: "forecast.read",
    summary: "Weekly demand forecasts with honest accuracy figures and confidence ranges.",
    arriving: [
      "Baseline and machine-learning models compared on your history",
      "Prediction ranges and confidence tiers",
      "Retraining on demand",
    ],
  },
  {
    href: "/simulator",
    label: "Digital Twin",
    icon: Waypoints,
    phase: 5,
    permission: "sim.read",
    summary: "Test supplier delays, demand swings and capacity loss without touching real stock.",
    arriving: [
      "Day-by-day stock and production projection",
      "Ten disruption types, alone or combined",
      "Shortage timeline, delayed orders and side-by-side scenario comparison",
    ],
  },
  {
    href: "/production",
    label: "Production planning",
    icon: Factory,
    phase: 3,
    permission: "production.read",
    summary: "Bills of materials and production orders, linked to the stock they consume.",
    arriving: [
      "Bills of materials with scrap allowance (Phase 3)",
      "Production orders and material reservations (Phase 3)",
      "Feasibility checks and alternative schedules (Phase 9)",
    ],
  },
  {
    href: "/copilot",
    label: "AI copilot",
    icon: Bot,
    phase: 7,
    permission: "copilot.use",
    summary: "Ask questions about your operations and get answers built only from your data.",
    arriving: [
      "Answers that cite the records they used",
      "Simulations and purchase plans on request",
      "Nothing is ordered or changed without your approval",
    ],
  },
  {
    href: "/analytics",
    label: "Analytics & reports",
    icon: ChartColumn,
    phase: 9,
    permission: "analytics.read",
    summary: "Spend, supplier performance and forecast accuracy over time.",
    arriving: ["Procurement spend", "Supplier scorecards", "Forecast accuracy tracking"],
  },
  {
    href: "/settings",
    label: "Settings",
    icon: Settings,
    phase: 2,
    summary: "Users, roles, organisation policies and the audit log.",
    arriving: [],
  },
];

export function moduleFor(href: string): ModuleInfo {
  const found = MODULES.find((m) => m.href === href);
  if (!found) throw new Error(`Unknown module ${href}`);
  return found;
}
