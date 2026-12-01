"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  ArrowRight,
  Boxes,
  CheckCircle2,
  Factory,
  Play,
  Sparkles,
  TrendingDown,
  Truck,
  Waypoints,
  Zap,
} from "lucide-react";
import * as React from "react";
import {
  Area,
  Bar,
  CartesianGrid,
  ComposedChart,
  Legend,
  Line,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { Button } from "@/components/ui/button";
import { Badge, Panel } from "@/components/ui/feedback";
import { Table, Td, Th } from "@/components/ui/table";
import { api } from "@/lib/api/client";
import {
  type DailySeriesResponse,
  type ScenarioModificationIn,
  type SimulationRunRequest,
} from "@/lib/api/types";
import { formatCurrency, formatDate } from "@/lib/utils";

// ── Types ────────────────────────────────────────────────────────────────────

interface LimitingFactor {
  type: string;
  item_sku?: string;
  line_name?: string;
  blocked_days?: number;
  units_lost?: number;
}

interface SimulatedOrder {
  order_id: string;
  number: string;
  item_sku: string;
  quantity: number;
  planned_start: string;
  planned_end: string;
  simulated_completion_date: string | null;
  delay_days: number;
  delay_is_lower_bound: boolean;
  units_completed_in_horizon: number;
  limiting_factors: LimitingFactor[];
  is_virtual: boolean;
}

interface SimulatedItem {
  item_id: string;
  sku: string;
  name: string;
  uom: string;
  opening_stock: number;
  safety_stock: number;
  reorder_level: number;
  first_shortage_date: string | null;
  shortage_days: number;
  peak_daily_gap: number;
  deferred_consumption_total: number;
  net_requirement: {
    quantity: number;
    first_needed_date: string | null;
    schedule: { date: string; cumulative_qty: number }[];
    quantity_incl_safety_stock: number;
  };
  safety_stock_violation_days: number;
  closing_stock_end: number;
}

interface Mitigation {
  id: string;
  rule: string;
  label: string;
  description: string;
  item_id: string;
  supplier_id: string | null;
  quantity: number;
  order_date: string;
  arrival_date: string;
  estimated_cost: number;
  feasibility: {
    lead_time_ok: boolean;
    moq_ok: boolean;
    capacity_ok: boolean;
    within_budget: boolean;
  };
  resolves: string[];
  verify_with: string;
}

interface SimulationRunResult {
  run_id: string;
  scenario_id: string | null;
  status: string;
  mode: string;
  engine_version: string;
  input_hash: string;
  result_hash: string;
  horizon: {
    start_date: string;
    end_date: string;
    days: number;
  };
  summary: {
    items_simulated: number;
    items_with_shortage: number;
    earliest_shortage: {
      item_id: string;
      sku: string;
      date: string;
      day: number;
    } | null;
    total_net_requirement_items: number;
    safety_stock_violation_item_days: number;
    production_orders: {
      total: number;
      delayed: number;
      max_delay_days: number;
      max_delay_is_lower_bound: boolean;
    };
    costs: {
      committed_receipts_value: number;
      simulated_replenishment_value: number;
      price_change_impact: number;
      currency: string;
    };
  };
  items: SimulatedItem[];
  production_orders: SimulatedOrder[];
  mitigations: Mitigation[];
  narrative: string;
  warnings: string[];
}

// Preset scenario definitions for demo
const PRESETS: { id: string; name: string; description: string; mods: ScenarioModificationIn[] }[] = [
  {
    id: "baseline",
    name: "Baseline (Current Plan)",
    description: "Unconstrained deterministic simulation with verified orders and promised PO delivery dates.",
    mods: [],
  },
  {
    id: "supplier_delay",
    name: "Supplier Delay (+10 Days)",
    description: "Key raw material supplier delayed by 10 days due to port congestion or yarn spinning outage.",
    mods: [
      {
        type: "supplier_delay",
        delay_days: 10,
        applies_to_new_orders: true,
        all: false,
        include_committed: false,
        order_day: 1,
        priority: 1,
      },
    ],
  },
  {
    id: "demand_surge",
    name: "Festive Demand Surge (+30%)",
    description: "Diwali/festival order book increases +30% across all active textile manufacturing orders.",
    mods: [
      {
        type: "demand_change",
        pct: 30,
        scope: "firm",
        all: false,
        applies_to_new_orders: true,
        include_committed: false,
        order_day: 1,
        priority: 1,
      },
    ],
  },
  {
    id: "capacity_cut",
    name: "Line Capacity Cut (-50%)",
    description: "Main weaving line capacity halved due to preventative motor overhaul or power rationing.",
    mods: [
      {
        type: "capacity_change",
        pct: -50,
        from_day: 1,
        to_day: 14,
        all: false,
        applies_to_new_orders: true,
        include_committed: false,
        order_day: 1,
        priority: 1,
      },
    ],
  },
];

export function SimulatorView() {
  const queryClient = useQueryClient();
  const [selectedPreset, setSelectedPreset] = React.useState("baseline");
  const [selectedItemKey, setSelectedItemKey] = React.useState<string | null>(null);
  const [customMods, setCustomMods] = React.useState<ScenarioModificationIn[]>([]);

  // 1. Run simulation mutation
  const runMutation = useMutation({
    mutationFn: async (payload: SimulationRunRequest) => {
      return await api<SimulationRunResult>("/simulations/run", {
        method: "POST",
        body: payload,
      });
    },
    onSuccess: (data) => {
      queryClient.setQueryData(["simulation-latest"], data);
      if (data.items.length > 0 && !selectedItemKey) {
        setSelectedItemKey(data.items[0].item_id);
      }
    },
  });

  const hasAutoRunRef = React.useRef(false);

  // Execute initial simulation run if no run cached yet
  React.useEffect(() => {
    if (hasAutoRunRef.current) return;
    hasAutoRunRef.current = true;
    runMutation.mutate({
      mode: "deterministic",
      save_scenario: false,
      scenario: {
        name: "Baseline Simulation",
        horizon_days: 30,
        options: {
          demand_source: "orders_plus_forecast",
          firm_fence_days: 14,
          replenishment_policy: "none",
          include_unapproved_pos: false,
          overdue_po_rule: { mode: "arrive_on_day", day: 1 },
        },
        modifications: [],
      },
    });
  }, [runMutation]);

  const runResult = runMutation.data;

  // 2. Fetch daily series for selected item
  const activeItemId = selectedItemKey || (runResult?.items[0]?.item_id ?? "");
  const { data: dailySeries, isLoading: isDailyLoading } = useQuery<DailySeriesResponse>({
    queryKey: ["simulation-daily", runResult?.run_id, activeItemId],
    queryFn: async () => {
      if (!runResult?.run_id || !activeItemId) {
        throw new Error("No run or item");
      }
      return await api<DailySeriesResponse>(
        `/simulations/${runResult.run_id}/daily?item_id=${encodeURIComponent(activeItemId)}`
      );
    },
    enabled: Boolean(runResult?.run_id && activeItemId),
  });

  // Handler for selecting a preset scenario
  const handleSelectPreset = (presetId: string) => {
    setSelectedPreset(presetId);
    const preset = PRESETS.find((p) => p.id === presetId);
    if (!preset) return;

    setCustomMods(preset.mods);
    runMutation.mutate({
      mode: "deterministic",
      save_scenario: false,
      scenario: {
        name: preset.name,
        description: preset.description,
        horizon_days: 30,
        options: {
          demand_source: "orders_plus_forecast",
          firm_fence_days: 14,
          replenishment_policy: "none",
          include_unapproved_pos: false,
          overdue_po_rule: { mode: "arrive_on_day", day: 1 },
        },
        modifications: preset.mods,
      },
    });
  };

  // Handler for 1-click mitigation apply
  const handleApplyMitigation = (mitigation: Mitigation) => {
    if (!runResult) return;
    const virtualMod: ScenarioModificationIn = {
      type: "add_virtual_po",
      supplier_id: mitigation.supplier_id ?? undefined,
      item_id: mitigation.item_id,
      quantity: mitigation.quantity,
      order_day: 1,
      all: false,
      applies_to_new_orders: true,
      include_committed: false,
      priority: 1,
    };
    const nextMods = [...customMods, virtualMod];
    setCustomMods(nextMods);
    setSelectedPreset("custom");

    runMutation.mutate({
      mode: "deterministic",
      save_scenario: false,
      scenario: {
        name: `Mitigated: ${runResult.scenario_id ?? "Scenario"} + ${mitigation.rule}`,
        description: `Closed-loop simulation applying ${mitigation.description}`,
        horizon_days: 30,
        options: {
          demand_source: "orders_plus_forecast",
          firm_fence_days: 14,
          replenishment_policy: "none",
          include_unapproved_pos: false,
          overdue_po_rule: { mode: "arrive_on_day", day: 1 },
        },
        modifications: nextMods,
      },
    });
  };

  // Format chart data
  const chartPoints = React.useMemo(() => {
    if (!dailySeries) return [];
    return dailySeries.dates.map((dt, idx) => ({
      date: dt.slice(5), // MM-DD
      closing: dailySeries.closing[idx],
      receipts: dailySeries.receipts[idx],
      safety_stock: dailySeries.safety_stock[idx],
      pab: dailySeries.pab[idx],
      gap: dailySeries.gap[idx],
    }));
  }, [dailySeries]);

  const activeItemMeta = runResult?.items.find((it: SimulatedItem) => it.item_id === activeItemId);

  return (
    <div className="space-y-6">
      {/* Header Banner */}
      <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <div className="flex items-center gap-2">
            <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-indigo-600/10 text-indigo-600">
              <Waypoints className="h-5 w-5" />
            </span>
            <h1 className="text-2xl font-bold tracking-tight text-foreground">Digital Twin Simulator</h1>
            <Badge tone="indigo">
              Module D • Deterministic
            </Badge>
          </div>
          <p className="mt-1 text-sm text-muted-foreground">
            Test supplier delays, festive demand surges and line breakdowns day-by-day without touching real inventory.
          </p>
        </div>

        <div className="flex items-center gap-2">
          <Button
            variant="primary"
            className="gap-2 bg-indigo-600 hover:bg-indigo-700 text-white"
            onClick={() => handleSelectPreset(selectedPreset)}
            loading={runMutation.isPending}
          >
            <Play className="h-4 w-4 fill-white" />
            Simulate Now
          </Button>
        </div>
      </div>

      {/* Disruption Presets Selector */}
      <Panel className="p-4 border-slate-200 dark:border-slate-800">
        <div className="flex flex-col gap-2">
          <span className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">
            What-If Scenario Presets
          </span>
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
            {PRESETS.map((preset) => {
              const active = selectedPreset === preset.id;
              return (
                <button
                  key={preset.id}
                  type="button"
                  onClick={() => handleSelectPreset(preset.id)}
                  className={`text-left p-3 rounded-lg border transition-all ${
                    active
                      ? "border-indigo-600 bg-indigo-50/50 dark:bg-indigo-950/30 shadow-sm"
                      : "border-border hover:border-slate-300 dark:hover:border-slate-700 bg-card"
                  }`}
                >
                  <div className="flex items-center justify-between font-medium text-sm text-foreground">
                    <span>{preset.name}</span>
                    {active && <span className="h-2 w-2 rounded-full bg-indigo-600" />}
                  </div>
                  <p className="mt-1 text-xs text-muted-foreground line-clamp-2">{preset.description}</p>
                </button>
              );
            })}
          </div>
        </div>
      </Panel>

      {/* Narrative Alert / Overview */}
      {runResult && (
        <div className="rounded-xl border border-indigo-200 bg-indigo-50/60 p-4 dark:border-indigo-900/50 dark:bg-indigo-950/20">
          <div className="flex items-start gap-3">
            <Sparkles className="mt-0.5 h-5 w-5 shrink-0 text-indigo-600 dark:text-indigo-400" />
            <div>
              <h4 className="text-sm font-semibold text-indigo-950 dark:text-indigo-200">Simulation Intelligence</h4>
              <p className="mt-1 text-sm text-indigo-900/90 dark:text-indigo-300/90 leading-relaxed">
                {runResult.narrative}
              </p>
            </div>
          </div>
        </div>
      )}

      {/* Summary KPI Cards */}
      {runResult && (
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-4">
          <Panel className="p-4">
            <span className="text-xs text-muted-foreground font-medium flex items-center gap-1.5">
              <AlertTriangle className="h-3.5 w-3.5 text-amber-500" /> Earliest Shortage
            </span>
            <div className="mt-2 flex items-baseline gap-2">
              <span className="text-xl font-bold tracking-tight text-foreground">
                {runResult.summary.earliest_shortage
                  ? `Day ${runResult.summary.earliest_shortage.day}`
                  : "None"}
              </span>
              {runResult.summary.earliest_shortage && (
                <span className="text-xs text-amber-600 font-medium">
                  {formatDate(runResult.summary.earliest_shortage.date)} ({runResult.summary.earliest_shortage.sku})
                </span>
              )}
            </div>
          </Panel>

          <Panel className="p-4">
            <span className="text-xs text-muted-foreground font-medium flex items-center gap-1.5">
              <Factory className="h-3.5 w-3.5 text-rose-500" /> Delayed Orders
            </span>
            <div className="mt-2 flex items-baseline gap-2">
              <span className="text-xl font-bold tracking-tight text-foreground">
                {runResult.summary.production_orders.delayed} / {runResult.summary.production_orders.total}
              </span>
              <span className="text-xs text-muted-foreground">
                Max {runResult.summary.production_orders.max_delay_days}d slip
              </span>
            </div>
          </Panel>

          <Panel className="p-4">
            <span className="text-xs text-muted-foreground font-medium flex items-center gap-1.5">
              <TrendingDown className="h-3.5 w-3.5 text-orange-500" /> Items at Risk
            </span>
            <div className="mt-2 flex items-baseline gap-2">
              <span className="text-xl font-bold tracking-tight text-foreground">
                {runResult.summary.items_with_shortage}
              </span>
              <span className="text-xs text-muted-foreground">
                of {runResult.summary.items_simulated} simulated
              </span>
            </div>
          </Panel>

          <Panel className="p-4">
            <span className="text-xs text-muted-foreground font-medium flex items-center gap-1.5">
              <Truck className="h-3.5 w-3.5 text-emerald-500" /> Committed PO Value
            </span>
            <div className="mt-2 flex items-baseline gap-2">
              <span className="text-xl font-bold tracking-tight text-foreground">
                {formatCurrency(runResult.summary.costs.committed_receipts_value)}
              </span>
              <span className="text-xs text-muted-foreground">in horizon</span>
            </div>
          </Panel>
        </div>
      )}

      {/* Main Stock Projection Chart */}
      <Panel className="p-5">
        <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between pb-4 border-b">
          <div>
            <h3 className="text-base font-semibold text-foreground flex items-center gap-2">
              <Boxes className="h-4 w-4 text-indigo-600" />
              Day-by-Day Stock Projection
            </h3>
            <p className="text-xs text-muted-foreground mt-0.5">
              Projected physical closing stock vs safety stock thresholds and incoming receipts over 30 days.
            </p>
          </div>

          {/* Item selector tabs */}
          {runResult && runResult.items.length > 0 && (
            <div className="flex flex-wrap gap-1.5">
              {runResult.items.slice(0, 5).map((it: SimulatedItem) => {
                const isSelected = it.item_id === activeItemId;
                return (
                  <button
                    key={it.item_id}
                    onClick={() => setSelectedItemKey(it.item_id)}
                    className={`px-2.5 py-1 text-xs font-medium rounded-md transition-colors ${
                      isSelected
                        ? "bg-indigo-600 text-white shadow-sm"
                        : "bg-muted text-muted-foreground hover:bg-slate-200 dark:hover:bg-slate-800"
                    }`}
                  >
                    {it.sku}
                    {it.shortage_days > 0 && (
                      <span className="ml-1.5 inline-block h-1.5 w-1.5 rounded-full bg-rose-400" />
                    )}
                  </button>
                );
              })}
            </div>
          )}
        </div>

        {/* Item Metadata bar */}
        {activeItemMeta && (
          <div className="mt-3 flex flex-wrap gap-4 text-xs text-muted-foreground bg-muted/40 p-2.5 rounded-lg">
            <span>
              <strong>SKU:</strong> {activeItemMeta.sku} ({activeItemMeta.name})
            </span>
            <span>
              <strong>Opening Stock:</strong> {activeItemMeta.opening_stock} {activeItemMeta.uom}
            </span>
            <span>
              <strong>Safety Stock:</strong> {activeItemMeta.safety_stock} {activeItemMeta.uom}
            </span>
            <span>
              <strong>Net Requirement:</strong>{" "}
              <span className={activeItemMeta.net_requirement.quantity > 0 ? "text-rose-600 font-semibold" : ""}>
                {activeItemMeta.net_requirement.quantity} {activeItemMeta.uom}
              </span>
            </span>
          </div>
        )}

        {/* Recharts chart container */}
        <div className="mt-4 h-[320px] w-full">
          {isDailyLoading ? (
            <div className="h-full flex items-center justify-center text-sm text-muted-foreground">
              Loading simulation projections...
            </div>
          ) : chartPoints.length > 0 ? (
            <ResponsiveContainer width="100%" height="100%">
              <ComposedChart data={chartPoints} margin={{ top: 10, right: 20, bottom: 20, left: 10 }}>
                <CartesianGrid strokeDasharray="3 3" opacity={0.3} />
                <XAxis dataKey="date" tick={{ fontSize: 11 }} />
                <YAxis tick={{ fontSize: 11 }} />
                <Tooltip
                  content={({ active, payload, label }) => {
                    if (!active || !payload?.length) return null;
                    return (
                      <div className="rounded-lg border bg-popover p-2.5 shadow-md text-xs space-y-1">
                        <div className="font-semibold text-foreground">{label}</div>
                        {payload.map((entry) => (
                          <div key={entry.name} className="flex justify-between gap-4">
                            <span style={{ color: entry.color }}>{entry.name}:</span>
                            <span className="font-mono font-medium">{Number(entry.value).toFixed(2)}</span>
                          </div>
                        ))}
                      </div>
                    );
                  }}
                />
                <Legend wrapperStyle={{ fontSize: 12, paddingTop: 10 }} />

                {/* Safety stock reference line */}
                {activeItemMeta && (
                  <ReferenceLine
                    y={activeItemMeta.safety_stock}
                    stroke="#ef4444"
                    strokeDasharray="4 4"
                    label={{ value: "Safety Stock", fill: "#ef4444", fontSize: 10, position: "top" }}
                  />
                )}

                {/* Incoming PO receipts bars */}
                <Bar dataKey="receipts" name="PO Receipts" fill="#10b981" barSize={12} radius={[4, 4, 0, 0]} />

                {/* Closing physical stock area */}
                <Area
                  type="monotone"
                  dataKey="closing"
                  name="Closing Stock"
                  stroke="#3b82f6"
                  fill="#3b82f6"
                  fillOpacity={0.15}
                  strokeWidth={2}
                />

                {/* PAB Net Requirement line */}
                <Line
                  type="monotone"
                  dataKey="pab"
                  name="PAB (Planning View)"
                  stroke="#8b5cf6"
                  strokeDasharray="3 3"
                  strokeWidth={1.5}
                  dot={false}
                />
              </ComposedChart>
            </ResponsiveContainer>
          ) : (
            <div className="h-full flex items-center justify-center text-sm text-muted-foreground">
              Select an item to view projected stock trajectory.
            </div>
          )}
        </div>
      </Panel>

      {/* Recommended Mitigations & Order Impacts (Two-column layout) */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        {/* Recommended Mitigations */}
        <Panel className="p-5">
          <div className="flex items-center justify-between pb-3 border-b">
            <h3 className="text-base font-semibold text-foreground flex items-center gap-2">
              <Zap className="h-4 w-4 text-amber-500" />
              Recommended Mitigations
            </h3>
            <Badge tone="neutral">
              Autonomous Planning
            </Badge>
          </div>

          <div className="mt-4 space-y-3">
            {runResult?.mitigations && runResult.mitigations.length > 0 ? (
              runResult.mitigations.map((mit: Mitigation) => (
                <div
                  key={mit.id}
                  className="p-3.5 rounded-lg border border-slate-200 dark:border-slate-800 bg-card hover:bg-accent/40 transition-colors"
                >
                  <div className="flex items-center justify-between">
                    <span className="text-xs font-semibold px-2 py-0.5 rounded bg-amber-100 dark:bg-amber-950/60 text-amber-800 dark:text-amber-300">
                      {mit.rule}
                    </span>
                    <span className="text-xs font-semibold text-foreground">
                      {formatCurrency(mit.estimated_cost)}
                    </span>
                  </div>

                  <p className="mt-2 text-xs text-foreground leading-relaxed">{mit.description}</p>

                  <div className="mt-3 flex items-center justify-between">
                    <div className="flex gap-1.5">
                      {mit.feasibility.lead_time_ok && (
                        <span className="text-[10px] text-emerald-600 bg-emerald-50 dark:bg-emerald-950 px-1.5 py-0.5 rounded font-medium">
                          Lead time OK
                        </span>
                      )}
                      {mit.feasibility.within_budget && (
                        <span className="text-[10px] text-indigo-600 bg-indigo-50 dark:bg-indigo-950 px-1.5 py-0.5 rounded font-medium">
                          In budget
                        </span>
                      )}
                    </div>

                    <Button
                      variant="secondary"
                      size="sm"
                      className="text-xs h-7 gap-1 text-indigo-600 hover:text-indigo-700"
                      onClick={() => handleApplyMitigation(mit)}
                      loading={runMutation.isPending}
                    >
                      Apply & Re-simulate <ArrowRight className="h-3 w-3" />
                    </Button>
                  </div>
                </div>
              ))
            ) : (
              <div className="py-8 text-center text-xs text-muted-foreground">
                <CheckCircle2 className="mx-auto h-6 w-6 text-emerald-500 mb-2" />
                No shortages projected; no mitigations required for this scenario.
              </div>
            )}
          </div>
        </Panel>

        {/* Impacted Production Orders */}
        <Panel className="p-5">
          <div className="flex items-center justify-between pb-3 border-b">
            <h3 className="text-base font-semibold text-foreground flex items-center gap-2">
              <Factory className="h-4 w-4 text-indigo-600" />
              Production Orders Impact
            </h3>
            <span className="text-xs text-muted-foreground">
              {runResult?.production_orders.length ?? 0} Orders Scheduled
            </span>
          </div>

          <div className="mt-4 overflow-x-auto">
            <Table>
              <thead>
                <tr>
                  <Th className="text-xs">Order</Th>
                  <Th className="text-xs">Item</Th>
                  <Th className="text-xs">Planned End</Th>
                  <Th className="text-xs">Delay</Th>
                  <Th className="text-xs">Limiting Factors</Th>
                </tr>
              </thead>
              <tbody>
                {runResult?.production_orders && runResult.production_orders.length > 0 ? (
                  runResult.production_orders.map((o: SimulatedOrder) => (
                    <tr key={o.order_id} className="text-xs">
                      <Td className="font-medium text-foreground">{o.number}</Td>
                      <Td>{o.item_sku}</Td>
                      <Td>{formatDate(o.planned_end)}</Td>
                      <Td>
                        {o.delay_days > 0 ? (
                          <span className="text-rose-600 font-semibold">
                            +{o.delay_days}d {o.delay_is_lower_bound && "(lb)"}
                          </span>
                        ) : (
                          <span className="text-emerald-600 font-medium">On time</span>
                        )}
                      </Td>
                      <Td>
                        {o.limiting_factors.length > 0 ? (
                          <div className="flex flex-wrap gap-1">
                            {o.limiting_factors.map((lf: LimitingFactor, i: number) => (
                              <span
                                key={i}
                                className="px-1.5 py-0.5 rounded bg-muted text-[10px] text-muted-foreground"
                              >
                                {lf.type === "material" ? `Short: ${lf.item_sku}` : "Line capacity"}
                              </span>
                            ))}
                          </div>
                        ) : (
                          <span className="text-muted-foreground text-[10px]">None</span>
                        )}
                      </Td>
                    </tr>
                  ))
                ) : (
                  <tr>
                    <Td colSpan={5} className="text-center py-6 text-muted-foreground">
                      No production orders simulated.
                    </Td>
                  </tr>
                )}
              </tbody>
            </Table>
          </div>
        </Panel>
      </div>
    </div>
  );
}
