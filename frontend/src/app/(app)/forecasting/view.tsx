"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  BrainCircuit,
  Check,
  CheckCircle2,
  Clock,
  Layers,
  LineChart,
  Play,
  RefreshCw,
  Sparkles,
  TrendingUp,
} from "lucide-react";
import * as React from "react";
import {
  Area,
  CartesianGrid,
  ComposedChart,
  Legend,
  Line,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { ItemSelect, useItems } from "@/components/domain/pickers";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Alert, Badge, Panel } from "@/components/ui/feedback";
import { Field, Input } from "@/components/ui/form";
import { Table, Td, Th } from "@/components/ui/table";
import { api } from "@/lib/api/client";
import {
  MODEL_TYPE_LABELS,
  type ActiveForecastOut,
  type DemandHistoryResponse,
  type ForecastModelOut,
  type ForecastRunDetail,
  type ForecastRunOut,
} from "@/lib/api/types";
import { hasPermission, useSession } from "@/lib/session";
import { formatDate } from "@/lib/utils";

// ── Types ────────────────────────────────────────────────────────────────────

interface ChartPoint {
  date: string;
  actual?: number;
  censored?: boolean;
  forecast?: number;
  p10?: number;
  p90?: number;
  range?: [number, number];
}

interface ForecastMetricsDict {
  wape?: number;
  mase?: number;
  rmse?: number;
  bias?: number;
  mae?: number;
  mape?: number;
}

interface TooltipPayloadItem {
  payload?: ChartPoint;
}

interface ChartTooltipProps {
  active?: boolean;
  payload?: TooltipPayloadItem[];
  label?: string;
}

interface DotProps {
  cx?: number;
  cy?: number;
  payload?: ChartPoint;
}

// ── Helpers ──────────────────────────────────────────────────────────────────

function extractErrorMessage(err: unknown, fallback: string): string {
  if (err && typeof err === "object") {
    const errorObj = err as { detail?: { message?: string }; message?: string };
    return errorObj.detail?.message || errorObj.message || fallback;
  }
  return fallback;
}

function formatPercent(val: number | null | undefined): string {
  if (val === null || val === undefined) return "—";
  return `${(val * 100).toFixed(1)}%`;
}

function formatDecimal(val: number | string | null | undefined, digits = 2): string {
  if (val === null || val === undefined) return "—";
  const num = typeof val === "number" ? val : Number(val);
  if (isNaN(num)) return "—";
  return num.toFixed(digits);
}

function ConfidenceTierBadge({ tier }: { tier: string | null | undefined }) {
  if (!tier) return <Badge tone="neutral">Unknown</Badge>;
  switch (tier.toUpperCase()) {
    case "HIGH":
      return (
        <Badge tone="success" className="font-semibold">
          High confidence (≥52 wks)
        </Badge>
      );
    case "MEDIUM":
      return (
        <Badge tone="indigo" className="font-semibold">
          Medium confidence (≥26 wks)
        </Badge>
      );
    case "LOW":
      return (
        <Badge tone="warning" className="font-semibold">
          Low confidence (8–25 wks)
        </Badge>
      );
    case "INSUFFICIENT":
    default:
      return (
        <Badge tone="danger" className="font-semibold">
          Insufficient history (&lt;8 wks)
        </Badge>
      );
  }
}

// ── Train Forecast Dialog ────────────────────────────────────────────────────

function TrainForecastDialog({
  open,
  onOpenChange,
  defaultItemId,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  defaultItemId?: string;
}) {
  const queryClient = useQueryClient();
  const [horizon, setHorizon] = React.useState("12");
  const [rebuildHistory, setRebuildHistory] = React.useState(true);
  const [scope, setScope] = React.useState<"selected" | "all">(
    defaultItemId ? "selected" : "all",
  );
  const [error, setError] = React.useState<string | null>(null);

  const trainMutation = useMutation({
    mutationFn: async () => {
      const body = {
        item_ids: scope === "selected" && defaultItemId ? [defaultItemId] : null,
        horizon_weeks: Number(horizon) || 12,
        rebuild_history: rebuildHistory,
      };
      return await api<{ status: string; job_id?: string; run_id?: string }>(
        "/forecasts/runs",
        {
          method: "POST",
          body,
        },
      );
    },
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["forecast-runs"] });
      await queryClient.invalidateQueries({ queryKey: ["forecast-active"] });
      await queryClient.invalidateQueries({ queryKey: ["forecast-history"] });
      onOpenChange(false);
    },
    onError: (err: unknown) => {
      setError(extractErrorMessage(err, "Training request failed."));
    },
  });

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent title="Train demand forecast models">
        <form
          onSubmit={(e) => {
            e.preventDefault();
            setError(null);
            trainMutation.mutate();
          }}
          className="grid gap-5"
        >
          {error && <Alert tone="danger">{error}</Alert>}

          <Field
            id="scope"
            label="Training scope"
            hint="Run global and baseline models across items or target the currently selected item."
          >
            <div className="flex gap-4 pt-1">
              <label className="flex items-center gap-2 text-sm text-ink cursor-pointer">
                <input
                  type="radio"
                  name="scope"
                  checked={scope === "all"}
                  onChange={() => setScope("all")}
                  className="accent-indigo"
                />
                All eligible active items
              </label>
              {defaultItemId && (
                <label className="flex items-center gap-2 text-sm text-ink cursor-pointer">
                  <input
                    type="radio"
                    name="scope"
                    checked={scope === "selected"}
                    onChange={() => setScope("selected")}
                    className="accent-indigo"
                  />
                  Only selected item
                </label>
              )}
            </div>
          </Field>

          <Field
            id="horizon"
            label="Forecast horizon (weeks)"
            hint="Number of future weeks to generate recursive forecasts and quantiles for (1–26 weeks)."
          >
            <Input
              type="number"
              min={1}
              max={26}
              value={horizon}
              onChange={(e) => setHorizon(e.target.value)}
              required
            />
          </Field>

          <Field
            id="rebuild"
            label="Historical ledger sync"
            hint="Rebuild weekly historical consumption points directly from stock transactions before training."
          >
            <label className="flex items-center gap-2 text-sm text-ink cursor-pointer pt-1">
              <input
                type="checkbox"
                checked={rebuildHistory}
                onChange={(e) => setRebuildHistory(e.target.checked)}
                className="accent-indigo size-4 rounded"
              />
              Rebuild demand history from ledger outflows (sales &amp; production)
            </label>
          </Field>

          <div className="flex justify-end gap-3 pt-3 border-t border-line">
            <Button
              type="button"
              variant="secondary"
              onClick={() => onOpenChange(false)}
            >
              Cancel
            </Button>
            <Button type="submit" loading={trainMutation.isPending}>
              <Play className="size-4 mr-2" />
              Start background training
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

// ── Rebuild History Dialog ───────────────────────────────────────────────────

function RebuildHistoryDialog({
  open,
  onOpenChange,
  itemId,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  itemId?: string;
}) {
  const queryClient = useQueryClient();
  const [successMsg, setSuccessMsg] = React.useState<string | null>(null);
  const [error, setError] = React.useState<string | null>(null);

  const rebuildMutation = useMutation({
    mutationFn: async () => {
      const body = itemId ? [itemId] : null;
      return await api<{ items_processed: number; weeks_created: number }>(
        "/forecasts/rebuild-history",
        {
          method: "POST",
          body,
        },
      );
    },
    onSuccess: async (data) => {
      setSuccessMsg(
        `History rebuilt: ${data.weeks_created} weekly points created across ${data.items_processed} item(s).`,
      );
      await queryClient.invalidateQueries({ queryKey: ["forecast-history"] });
      await queryClient.invalidateQueries({ queryKey: ["forecast-active"] });
    },
    onError: (err: unknown) => {
      setError(extractErrorMessage(err, "Rebuilding history failed."));
    },
  });

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent title="Rebuild demand history from ledger">
        <div className="grid gap-4">
          <p className="text-sm text-ink-muted leading-relaxed">
            This parses all ledger stock transactions (sales issues and production
            consumption) into continuous weekly Monday-anchored demand points,
            filling zero-outflow periods and flagging stockout suppression weeks as censored.
          </p>

          {error && <Alert tone="danger">{error}</Alert>}
          {successMsg && <Alert tone="success">{successMsg}</Alert>}

          <div className="flex justify-end gap-3 pt-3 border-t border-line">
            <Button
              type="button"
              variant="secondary"
              onClick={() => {
                setSuccessMsg(null);
                setError(null);
                onOpenChange(false);
              }}
            >
              Close
            </Button>
            {!successMsg && (
              <Button
                type="button"
                loading={rebuildMutation.isPending}
                onClick={() => rebuildMutation.mutate()}
              >
                <RefreshCw className="size-4 mr-2" />
                Rebuild now
              </Button>
            )}
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}

// ── Custom Tooltip for Recharts ──────────────────────────────────────────────

function ChartTooltip({ active, payload, label }: ChartTooltipProps) {
  if (!active || !payload || !payload.length) return null;
  const data = payload[0]?.payload;
  if (!data) return null;

  return (
    <div className="rounded-lg border border-line bg-surface/95 p-3.5 shadow-xl backdrop-blur-md text-xs grid gap-1.5 min-w-[200px]">
      <div className="font-semibold text-ink border-b border-line/60 pb-1 flex justify-between items-center">
        <span>Week of {label}</span>
        {data.censored && (
          <span className="text-[10px] uppercase font-bold text-turmeric bg-turmeric-soft px-1.5 py-0.5 rounded">
            Stockout Censored
          </span>
        )}
      </div>

      {data.actual !== undefined && (
        <div className="flex justify-between items-center text-ink">
          <span className="flex items-center gap-1.5 text-blue-600 font-medium">
            <span className="size-2 rounded-full bg-blue-600 inline-block" />
            Historical Actual:
          </span>
          <span className="font-mono font-semibold">{formatDecimal(data.actual, 2)}</span>
        </div>
      )}

      {data.forecast !== undefined && (
        <div className="flex justify-between items-center text-ink">
          <span className="flex items-center gap-1.5 text-purple-600 font-medium">
            <span className="size-2 rounded-full bg-purple-600 inline-block" />
            Forecast (Point):
          </span>
          <span className="font-mono font-semibold">{formatDecimal(data.forecast, 2)}</span>
        </div>
      )}

      {data.p10 !== undefined && data.p90 !== undefined && (
        <div className="flex justify-between items-center text-ink-muted pt-1 border-t border-line/40">
          <span className="flex items-center gap-1.5">
            <span className="size-2 rounded-sm bg-purple-300 inline-block" />
            P10–P90 Envelope:
          </span>
          <span className="font-mono">
            [{formatDecimal(data.p10, 1)} — {formatDecimal(data.p90, 1)}]
          </span>
        </div>
      )}
    </div>
  );
}

// ── Main View Component ──────────────────────────────────────────────────────

export function DemandForecastingView() {
  const { data: me } = useSession();
  const queryClient = useQueryClient();
  const canTrain = hasPermission(me, "forecast.train");

  const [selectedItemId, setSelectedItemId] = React.useState<string>("");
  const [trainDialogOpen, setTrainDialogOpen] = React.useState(false);
  const [rebuildDialogOpen, setRebuildDialogOpen] = React.useState(false);
  const [actionError, setActionError] = React.useState<string | null>(null);

  // Fetch items for the picker
  const itemsQuery = useItems();

  // Derive effective item: either user selection or first available item
  const firstItemId = itemsQuery.data?.items?.[0]?.id ?? "";
  const currentItemId = selectedItemId || firstItemId;

  // Fetch active forecast for selected item
  const activeForecastQuery = useQuery({
    queryKey: ["forecast-active", currentItemId],
    queryFn: () =>
      currentItemId
        ? api<ActiveForecastOut>(`/forecasts/items/${currentItemId}`)
        : null,
    enabled: Boolean(currentItemId),
  });

  // Fetch demand history for selected item
  const historyQuery = useQuery({
    queryKey: ["forecast-history", currentItemId],
    queryFn: () =>
      currentItemId
        ? api<DemandHistoryResponse>(`/forecasts/history?item_id=${currentItemId}`)
        : null,
    enabled: Boolean(currentItemId),
  });

  // Fetch recent forecast runs
  const runsQuery = useQuery({
    queryKey: ["forecast-runs"],
    queryFn: () => api<ForecastRunOut[]>("/forecasts/runs?limit=10"),
  });

  // Fetch run detail to get full leaderboard of models
  const activeData = activeForecastQuery.data;
  const runDetailQuery = useQuery({
    queryKey: ["forecast-run-detail", activeData?.run_id],
    queryFn: () =>
      activeData?.run_id
        ? api<ForecastRunDetail>(`/forecasts/runs/${activeData.run_id}`)
        : null,
    enabled: Boolean(activeData?.run_id),
  });

  // Activate model mutation
  const activateModelMutation = useMutation({
    mutationFn: async (modelId: string) => {
      setActionError(null);
      return await api<ActiveForecastOut>(
        `/forecasts/items/${currentItemId}/activate`,
        {
          method: "POST",
          body: { model_id: modelId },
        },
      );
    },
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["forecast-active"] });
      await queryClient.invalidateQueries({ queryKey: ["forecast-run-detail"] });
    },
    onError: (err: unknown) => {
      setActionError(extractErrorMessage(err, "Failed to activate model."));
    },
  });

  // Build merged chart dataset
  const historyPoints = historyQuery.data?.points;
  const activeValues = activeData?.values;

  const chartData = React.useMemo(() => {
    const points: ChartPoint[] = [];
    const dateMap = new Map<string, ChartPoint>();

    // Add historical points
    if (historyPoints) {
      for (const pt of historyPoints) {
        const item: ChartPoint = {
          date: pt.period_start,
          actual: Number(pt.quantity),
          censored: pt.censored,
          forecast: undefined,
          p10: undefined,
          p90: undefined,
          range: undefined,
        };
        dateMap.set(pt.period_start, item);
        points.push(item);
      }
    }

    // Add forecast points
    if (activeValues) {
      for (const val of activeValues) {
        const existing = dateMap.get(val.period_start);
        const forecastVal = Number(val.point);
        const p10Val = Number(val.p10);
        const p90Val = Number(val.p90);

        if (existing) {
          existing.forecast = forecastVal;
          existing.p10 = p10Val;
          existing.p90 = p90Val;
          existing.range = [p10Val, p90Val];
        } else {
          const item: ChartPoint = {
            date: val.period_start,
            actual: undefined,
            censored: false,
            forecast: forecastVal,
            p10: p10Val,
            p90: p90Val,
            range: [p10Val, p90Val],
          };
          dateMap.set(val.period_start, item);
          points.push(item);
        }
      }
    }

    points.sort((a, b) => a.date.localeCompare(b.date));
    return points;
  }, [historyPoints, activeValues]);

  const metrics = (activeData?.metrics as ForecastMetricsDict) || {};
  const selectedItemObj = itemsQuery.data?.items.find((i) => i.id === currentItemId);

  // Models evaluated for the selected item in the run
  const runModels = runDetailQuery.data?.models;
  const itemModels = React.useMemo(() => {
    if (!runModels) return [];
    return runModels.filter((m) => m.item_id === currentItemId);
  }, [runModels, currentItemId]);

  return (
    <div className="grid gap-6 pb-12">
      {/* ── Top Header & Actions ────────────────────────────────────────────── */}
      <header className="flex flex-wrap items-center justify-between gap-4 border-b border-line pb-5">
        <div>
          <div className="flex items-center gap-2">
            <span className="flex size-9 items-center justify-center rounded-lg bg-indigo-soft text-indigo">
              <BrainCircuit className="size-5" />
            </span>
            <h1 className="text-2xl font-bold tracking-tight text-ink">
              Demand forecasting
            </h1>
            <Badge tone="indigo" className="font-semibold text-xs ml-1">
              Phase 4 · Module C
            </Badge>
          </div>
          <p className="mt-1 text-sm text-ink-muted max-w-3xl">
            Machine learning and baseline demand models trained on transactional history.
            Features rolling-origin backtests, stockout suppression censorship, and P10–P90
            prediction intervals.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-3">
          {canTrain && (
            <>
              <Button
                variant="secondary"
                size="sm"
                onClick={() => setRebuildDialogOpen(true)}
              >
                <RefreshCw className="size-4 mr-1.5" />
                Rebuild history
              </Button>

              <Button
                size="sm"
                onClick={() => setTrainDialogOpen(true)}
              >
                <Sparkles className="size-4 mr-1.5" />
                Train models
              </Button>
            </>
          )}
        </div>
      </header>

      {actionError && <Alert tone="danger">{actionError}</Alert>}

      {/* ── Item Selector & Status Banner ───────────────────────────────────── */}
      <Panel className="bg-surface/60 backdrop-blur-sm shadow-sm border border-line">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div className="flex flex-wrap items-center gap-3 min-w-[280px]">
            <span className="text-xs font-semibold text-ink-muted uppercase tracking-wider">
              Product SKU:
            </span>
            <div className="w-80">
              <ItemSelect
                value={currentItemId}
                onChange={setSelectedItemId}
                placeholder="Select product to view forecast"
              />
            </div>
          </div>

          {currentItemId && activeData && (
            <div className="flex flex-wrap items-center gap-3">
              <span className="text-xs text-ink-muted">Confidence:</span>
              <ConfidenceTierBadge tier={activeData.confidence_tier} />
              {activeData.history_count !== undefined && (
                <span className="text-xs text-ink-muted font-medium bg-greige px-2.5 py-1 rounded-md">
                  {activeData.history_count} weeks history
                </span>
              )}
            </div>
          )}
        </div>
      </Panel>

      {/* ── Key Metrics Cards ───────────────────────────────────────────────── */}
      {currentItemId && (
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
          {/* Active Model */}
          <div className="rounded-xl border border-line bg-surface p-4 shadow-sm flex flex-col justify-between">
            <div className="flex items-center justify-between text-xs text-ink-muted">
              <span className="font-semibold uppercase tracking-wider flex items-center gap-1.5">
                <BrainCircuit className="size-3.5 text-indigo" />
                Active Model
              </span>
              {activeData?.model_type && (
                <Badge tone="success" className="text-[10px]">
                  Live
                </Badge>
              )}
            </div>
            <div className="my-2">
              <div className="text-lg font-bold text-ink">
                {activeData?.model_type
                  ? MODEL_TYPE_LABELS[activeData.model_type] || activeData.model_type
                  : "No forecast yet"}
              </div>
              <p className="text-xs text-ink-muted line-clamp-2 mt-0.5">
                {activeData?.selection_reason || "Run training to generate initial forecast."}
              </p>
            </div>
            <div className="text-[11px] text-ink-muted flex items-center gap-1 pt-1 border-t border-line/60">
              <Clock className="size-3" />
              <span>
                Horizon: {activeData?.values?.length || 12} weeks ahead
              </span>
            </div>
          </div>

          {/* WAPE Metric */}
          <div className="rounded-xl border border-line bg-surface p-4 shadow-sm flex flex-col justify-between">
            <div className="flex items-center justify-between text-xs text-ink-muted">
              <span className="font-semibold uppercase tracking-wider flex items-center gap-1.5">
                <TrendingUp className="size-3.5 text-leaf" />
                Forecast WAPE
              </span>
              <span className="text-[11px] text-ink-muted">Weighted abs % err</span>
            </div>
            <div className="my-2">
              <div className="text-2xl font-bold font-mono text-ink">
                {metrics?.wape !== undefined ? formatPercent(metrics.wape) : "—"}
              </div>
              <p className="text-xs text-ink-muted mt-0.5">
                Evaluated over rolling origins
              </p>
            </div>
            <div className="text-[11px] text-ink-muted pt-1 border-t border-line/60">
              {metrics?.wape !== undefined && metrics.wape <= 0.2 ? (
                <span className="text-leaf font-medium flex items-center gap-1">
                  <CheckCircle2 className="size-3" /> Within 20% high-accuracy target
                </span>
              ) : (
                <span>Lower error indicates tighter inventory safety stock</span>
              )}
            </div>
          </div>

          {/* MASE Metric */}
          <div className="rounded-xl border border-line bg-surface p-4 shadow-sm flex flex-col justify-between">
            <div className="flex items-center justify-between text-xs text-ink-muted">
              <span className="font-semibold uppercase tracking-wider flex items-center gap-1.5">
                <Activity className="size-3.5 text-blue-600" />
                MASE (Scaled error)
              </span>
              <span className="text-[11px] text-ink-muted">vs Naive &lt; 1.0</span>
            </div>
            <div className="my-2">
              <div className="text-2xl font-bold font-mono text-ink">
                {metrics?.mase !== undefined ? formatDecimal(metrics.mase, 3) : "—"}
              </div>
              <p className="text-xs text-ink-muted mt-0.5">
                {metrics?.mase !== undefined && metrics.mase < 1.0
                  ? "Outperforms one-step naive benchmark"
                  : "Mean absolute scaled error"}
              </p>
            </div>
            <div className="text-[11px] text-ink-muted pt-1 border-t border-line/60">
              <span>Denominator: in-sample naive 1-step errors</span>
            </div>
          </div>

          {/* RMSE & Bias */}
          <div className="rounded-xl border border-line bg-surface p-4 shadow-sm flex flex-col justify-between">
            <div className="flex items-center justify-between text-xs text-ink-muted">
              <span className="font-semibold uppercase tracking-wider flex items-center gap-1.5">
                <Layers className="size-3.5 text-purple-600" />
                RMSE &amp; Bias
              </span>
              <span className="text-[11px] text-ink-muted">Dispersion</span>
            </div>
            <div className="my-2 grid grid-cols-2 gap-2">
              <div>
                <span className="text-[11px] text-ink-muted block">RMSE</span>
                <span className="text-lg font-bold font-mono text-ink">
                  {metrics?.rmse !== undefined ? formatDecimal(metrics.rmse, 1) : "—"}
                </span>
              </div>
              <div>
                <span className="text-[11px] text-ink-muted block">Bias</span>
                <span
                  className={`text-lg font-bold font-mono ${
                    metrics?.bias && Math.abs(metrics.bias) > 5
                      ? "text-turmeric"
                      : "text-ink"
                  }`}
                >
                  {metrics?.bias !== undefined
                    ? `${metrics.bias > 0 ? "+" : ""}${formatDecimal(metrics.bias, 1)}`
                    : "—"}
                </span>
              </div>
            </div>
            <div className="text-[11px] text-ink-muted pt-1 border-t border-line/60">
              <span>Unit: {selectedItemObj?.base_uom?.code || "base unit"}</span>
            </div>
          </div>
        </div>
      )}

      {/* ── Time Series Interactive Chart ───────────────────────────────────── */}
      <Panel
        title="Weekly Demand History &amp; Forecast Envelope"
        description="Historical actuals with stockout censorship detection (blue line) and multi-step recursive projection with P10–P90 empirical quantiles (purple band)."
      >
        {chartData.length === 0 ? (
          <div className="flex flex-col items-center justify-center py-16 text-center">
            <div className="size-12 rounded-full bg-indigo-soft text-indigo flex items-center justify-center mb-3">
              <LineChart className="size-6" />
            </div>
            <h3 className="text-base font-semibold text-ink">
              No demand or forecast data available
            </h3>
            <p className="text-sm text-ink-muted max-w-sm mt-1">
              Select an item or click &ldquo;Rebuild history&rdquo; to sync sales outflows and
              generate your initial model.
            </p>
            {canTrain && (
              <Button
                className="mt-4"
                size="sm"
                onClick={() => setTrainDialogOpen(true)}
              >
                <Sparkles className="size-4 mr-1.5" />
                Run initial training
              </Button>
            )}
          </div>
        ) : (
          <div className="w-full h-80 pt-2">
            <ResponsiveContainer width="100%" height="100%">
              <ComposedChart
                data={chartData}
                margin={{ top: 10, right: 30, left: 10, bottom: 20 }}
              >
                <defs>
                  <linearGradient id="pRangeGrad" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="5%" stopColor="#818cf8" stopOpacity={0.35} />
                    <stop offset="95%" stopColor="#c7d2fe" stopOpacity={0.05} />
                  </linearGradient>
                </defs>
                <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" opacity={0.6} />
                <XAxis
                  dataKey="date"
                  tickFormatter={(val: string) => {
                    const parts = val.split("-");
                    return parts.length >= 3 ? `${parts[1]}/${parts[2]}` : val;
                  }}
                  stroke="#94a3b8"
                  fontSize={11}
                  tickMargin={8}
                />
                <YAxis
                  stroke="#94a3b8"
                  fontSize={11}
                  tickMargin={8}
                  unit={` ${selectedItemObj?.base_uom?.code || ""}`}
                />
                <Tooltip content={<ChartTooltip />} />
                <Legend
                  verticalAlign="top"
                  align="right"
                  wrapperStyle={{ paddingBottom: 12, fontSize: 12 }}
                />

                {/* P90 upper line and shaded envelope */}
                <Area
                  type="monotone"
                  dataKey="p90"
                  stroke="#a78bfa"
                  strokeWidth={1}
                  strokeDasharray="3 3"
                  fill="url(#pRangeGrad)"
                  name="P90 Upper Bound"
                  connectNulls
                />

                {/* P10 lower line */}
                <Line
                  type="monotone"
                  dataKey="p10"
                  stroke="#c4b5fd"
                  strokeWidth={1}
                  strokeDasharray="3 3"
                  dot={false}
                  name="P10 Lower Bound"
                  connectNulls
                />

                {/* Historical Demand Actuals */}
                <Line
                  type="monotone"
                  dataKey="actual"
                  stroke="#2563eb"
                  strokeWidth={2.2}
                  name="Historical Demand"
                  dot={(props: DotProps) => {
                    const { cx, cy, payload } = props;
                    if (!cx || !cy) return null;
                    if (payload?.censored) {
                      return (
                        <circle
                          key={`cens-${payload.date}`}
                          cx={cx}
                          cy={cy}
                          r={4.5}
                          fill="#f59e0b"
                          stroke="#ffffff"
                          strokeWidth={1.5}
                        />
                      );
                    }
                    return (
                      <circle
                        key={`pt-${payload?.date}`}
                        cx={cx}
                        cy={cy}
                        r={2.5}
                        fill="#2563eb"
                      />
                    );
                  }}
                  connectNulls
                />

                {/* Forecast Point Projection */}
                <Line
                  type="monotone"
                  dataKey="forecast"
                  stroke="#7c3aed"
                  strokeWidth={2.5}
                  strokeDasharray="5 5"
                  name="Forecast Point"
                  dot={{ r: 3, fill: "#7c3aed" }}
                  connectNulls
                />
              </ComposedChart>
            </ResponsiveContainer>
          </div>
        )}
      </Panel>

      {/* ── Model Evaluation & Leaderboard Table ────────────────────────────── */}
      <Panel
        title="Model Comparison &amp; Activation"
        description="Every model candidate evaluated during backtests. The algorithm auto-selects XGBoost when it improves baseline WAPE by ≥5% and assigns confidence tiers."
      >
        {itemModels.length === 0 ? (
          <p className="text-sm text-ink-muted py-4">
            No model evaluations recorded for this item yet. Run training to populate candidate models.
          </p>
        ) : (
          <div className="overflow-x-auto">
            <Table>
              <thead>
                <tr>
                  <Th>Model Architecture</Th>
                  <Th>Confidence Tier</Th>
                  <Th>WAPE</Th>
                  <Th>MASE</Th>
                  <Th>RMSE</Th>
                  <Th>Bias</Th>
                  <Th>Status</Th>
                  {canTrain && <Th className="text-right">Action</Th>}
                </tr>
              </thead>
              <tbody>
                {itemModels.map((m: ForecastModelOut) => {
                  const mMetrics = (m.metrics as ForecastMetricsDict) || {};
                  const isCurrentActive = Boolean(m.is_active);

                  return (
                    <tr
                      key={m.id}
                      className={isCurrentActive ? "bg-indigo-soft/30 font-medium" : ""}
                    >
                      <Td>
                        <div>
                          <span className="font-semibold text-ink">
                            {MODEL_TYPE_LABELS[m.model_type] || m.model_type}
                          </span>
                          {m.selection_reason && (
                            <span className="block text-xs text-ink-muted">
                              {m.selection_reason}
                            </span>
                          )}
                        </div>
                      </Td>
                      <Td>
                        <ConfidenceTierBadge tier={m.confidence_tier} />
                      </Td>
                      <Td>
                        <span className="font-mono text-ink">
                          {mMetrics?.wape !== undefined ? formatPercent(mMetrics.wape) : "—"}
                        </span>
                      </Td>
                      <Td>
                        <span className="font-mono text-ink">
                          {mMetrics?.mase !== undefined ? formatDecimal(mMetrics.mase, 3) : "—"}
                        </span>
                      </Td>
                      <Td>
                        <span className="font-mono text-ink">
                          {mMetrics?.rmse !== undefined ? formatDecimal(mMetrics.rmse, 2) : "—"}
                        </span>
                      </Td>
                      <Td>
                        <span
                          className={`font-mono ${
                            mMetrics?.bias && Math.abs(mMetrics.bias) > 5
                              ? "text-turmeric"
                              : "text-ink"
                          }`}
                        >
                          {mMetrics?.bias !== undefined
                            ? `${mMetrics.bias > 0 ? "+" : ""}${formatDecimal(mMetrics.bias, 1)}`
                            : "—"}
                        </span>
                      </Td>
                      <Td>
                        {isCurrentActive ? (
                          <Badge tone="success" className="font-semibold">
                            Active
                          </Badge>
                        ) : (
                          <span className="text-xs text-ink-muted">Candidate</span>
                        )}
                      </Td>
                      {canTrain && (
                        <Td className="text-right">
                          {isCurrentActive ? (
                            <span className="text-xs text-ink-muted font-medium flex items-center justify-end gap-1 text-leaf">
                              <Check className="size-3.5" /> Pinned
                            </span>
                          ) : (
                            <Button
                              variant="secondary"
                              size="sm"
                              loading={
                                activateModelMutation.isPending &&
                                activateModelMutation.variables === m.id
                              }
                              onClick={() => activateModelMutation.mutate(m.id)}
                            >
                              Activate
                            </Button>
                          )}
                        </Td>
                      )}
                    </tr>
                  );
                })}
              </tbody>
            </Table>
          </div>
        )}
      </Panel>

      {/* ── Forecast Runs History ───────────────────────────────────────────── */}
      <Panel
        title="Recent Forecast Training Runs"
        description="Audit log of automated background training executions, parameters, and code versions (FR-FCST-07, FR-FCST-10)."
      >
        {!runsQuery.data || runsQuery.data.length === 0 ? (
          <p className="text-sm text-ink-muted py-4">No forecast runs recorded yet.</p>
        ) : (
          <div className="overflow-x-auto">
            <Table>
              <thead>
                <tr>
                  <Th>Run ID</Th>
                  <Th>Created</Th>
                  <Th>Horizon</Th>
                  <Th>Code Version</Th>
                  <Th>Status</Th>
                </tr>
              </thead>
              <tbody>
                {runsQuery.data.map((r) => (
                  <tr key={r.id}>
                    <Td>
                      <span className="font-mono text-xs text-ink font-semibold">
                        {r.id.slice(0, 8)}…
                      </span>
                    </Td>
                    <Td>
                      <span className="text-xs text-ink-muted">
                        {formatDate(r.created_at)}
                      </span>
                    </Td>
                    <Td>
                      <span className="text-xs text-ink font-medium">
                        {r.horizon_weeks} weeks
                      </span>
                    </Td>
                    <Td>
                      <span className="font-mono text-xs text-ink-muted">
                        {r.code_version}
                      </span>
                    </Td>
                    <Td>
                      {r.status === "completed" ? (
                        <Badge tone="success">Completed</Badge>
                      ) : r.status === "failed" ? (
                        <Badge tone="danger">Failed</Badge>
                      ) : (
                        <Badge tone="warning">Queued</Badge>
                      )}
                    </Td>
                  </tr>
                ))}
              </tbody>
            </Table>
          </div>
        )}
      </Panel>

      {/* ── Dialogs ─────────────────────────────────────────────────────────── */}
      <TrainForecastDialog
        open={trainDialogOpen}
        onOpenChange={setTrainDialogOpen}
        defaultItemId={currentItemId}
      />
      <RebuildHistoryDialog
        open={rebuildDialogOpen}
        onOpenChange={setRebuildDialogOpen}
        itemId={currentItemId}
      />
    </div>
  );
}
