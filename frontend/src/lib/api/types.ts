/** Friendly aliases over the generated OpenAPI types (`npm run gen:api`). */
import type { components } from "./schema";

type S = components["schemas"];

export type UserOut = S["UserOut"];
export type OrganizationOut = S["OrganizationOut"];
export type MeOut = S["MeOut"];
export type SessionOut = S["SessionOut"];
export type UserRole = S["UserRole"];
export type OrgSettings = S["OrgSettings"];
export type OrgSettingsOut = S["OrgSettingsOut"];
export type AuditLogOut = S["AuditLogOut"];
export type UserDirectoryEntry = S["UserDirectoryEntry"];
export type Page<T> = {
  items: T[];
  total: number;
  page: number;
  page_size: number;
  pages: number;
};

// Inventory
export type DataSource = S["DataSource"];
export type ItemType = S["ItemType"];
export type ItemOut = S["ItemOut"];
export type ItemDetail = S["ItemDetail"];
export type ItemRef = S["ItemRef"];
export type UomOut = S["UomOut"];
export type CategoryOut = S["CategoryOut"];
export type ConversionOut = S["ConversionOut"];
export type WarehouseOut = S["WarehouseOut"];
export type BalanceOut = S["BalanceOut"];
export type BalanceStatus = S["BalanceStatus"];
export type PolicyOut = S["PolicyOut"];
export type TransactionOut = S["TransactionOut"];
export type TxnType = S["TxnType"];
export type MovementType = S["MovementType"];
export type ReasonCode = S["ReasonCode"];
export type PostingOut = S["PostingOut"];
export type InventoryDashboard = S["InventoryDashboard"];
export type ImportResult = S["ImportResult"];
export type AlertOut = S["AlertOut"];
export type AlertRule = S["AlertRule"];

// Procurement
export type SupplierOut = S["SupplierOut"];
export type SupplierRef = S["SupplierRef"];
export type SupplierItemOut = S["SupplierItemOut"];
export type SupplierPerformance = S["SupplierPerformance"];
export type PriceHistoryOut = S["PriceHistoryOut"];
export type QuotationOut = S["QuotationOut"];
export type QuotationStatus = S["QuotationStatus"];
export type QuoteComparison = S["QuoteComparison"];
export type RequisitionOut = S["RequisitionOut"];
export type RequisitionStatus = S["RequisitionStatus"];
export type POOut = S["POOut"];
export type POSummary = S["POSummary"];
export type POStatus = S["POStatus"];
export type POLineOut = S["POLineOut"];
export type StatusHistoryOut = S["StatusHistoryOut"];
export type ReceiptOut = S["ReceiptOut"];

// Production
export type ProductionLineOut = S["ProductionLineOut"];
export type HolidayOut = S["HolidayOut"];
export type BomOut = S["BomOut"];
export type BomSummary = S["BomSummary"];
export type ProductionOrderOut = S["ProductionOrderOut"];
export type ProductionStatus = S["ProductionStatus"];
export type RequirementsOut = S["RequirementsOut"];
export type ProductionPostingOut = S["ProductionPostingOut"];

// Forecasting
export type DemandPointOut = S["DemandPointOut"];
export type DemandHistoryResponse = S["DemandHistoryResponse"];
export type ForecastValueOut = S["ForecastValueOut"];
export type ForecastModelOut = S["ForecastModelOut"];
export type ActiveForecastOut = S["ActiveForecastOut"];
export type ForecastRunOut = S["ForecastRunOut"];
export type ForecastRunDetail = S["ForecastRunDetail"];
export type ForecastRunCreate = S["ForecastRunCreate"];
export type ModelActivateRequest = S["ModelActivateRequest"];
export type RebuildHistoryResponse = S["RebuildHistoryResponse"];

export type SimulationRunRequest = S["SimulationRunRequest"];
export type ScenarioIn = S["ScenarioIn"];
export type ScenarioModificationIn = S["ScenarioModificationIn"];
export type DailySeriesResponse = S["DailySeriesResponse"];
export type SnapshotSummaryResponse = S["SnapshotSummaryResponse"];
export type ScenarioResponse = S["ScenarioResponse"];
export type SimulationRunSummaryResponse = S["SimulationRunSummaryResponse"];

export const CONFIDENCE_TIER_LABELS: Record<string, string> = {
  HIGH: "High confidence (≥52 wks)",
  MEDIUM: "Medium confidence (≥26 wks)",
  LOW: "Low confidence (8-25 wks)",
  INSUFFICIENT: "Insufficient history (<8 wks)",
};

export const MODEL_TYPE_LABELS: Record<string, string> = {
  xgboost: "XGBoost (Multi-step recursive)",
  seasonal_naive: "Seasonal Naive (52-week)",
  ses: "Exponential Smoothing (SES)",
  ma8: "Moving Average (8-wk)",
  ma4: "Moving Average (4-wk)",
  naive: "Naive baseline",
};

export const ROLE_LABELS: Record<UserRole, string> = {
  admin: "Administrator",
  inventory_manager: "Inventory manager",
  procurement_manager: "Procurement manager",
  production_manager: "Production manager",
  business_owner: "Business owner",
};

export const ROLE_DESCRIPTIONS: Record<UserRole, string> = {
  admin: "Manages users, organisation settings and every module.",
  inventory_manager: "Items, warehouses, stock movements and goods receipts.",
  procurement_manager: "Suppliers, quotations, purchase orders and approvals.",
  production_manager: "Bills of materials, production orders and what-if runs.",
  business_owner: "Dashboards, forecasts, scenarios and high-value approvals.",
};

export const ITEM_TYPE_LABELS: Record<ItemType, string> = {
  raw_material: "Raw material",
  packaging: "Packaging",
  consumable: "Consumable",
  semi_finished: "Semi-finished",
  finished_good: "Finished good",
};

export const TXN_LABELS: Record<TxnType, string> = {
  opening_balance: "Opening balance",
  purchase_receipt: "Goods receipt",
  production_output: "Production output",
  production_consumption: "Production consumption",
  issue: "Issue",
  transfer_out: "Transfer out",
  transfer_in: "Transfer in",
  adjustment_in: "Adjustment in",
  adjustment_out: "Adjustment out",
  scrap: "Scrap",
};

export const MOVEMENT_LABELS: Record<MovementType, string> = {
  issue: "Issue",
  transfer: "Transfer between warehouses",
  adjustment_in: "Adjustment in",
  adjustment_out: "Adjustment out",
  scrap: "Scrap",
  opening_balance: "Opening balance",
  production_consumption: "Production consumption",
  production_output: "Production output",
};

export const REASON_LABELS: Record<ReasonCode, string> = {
  count_correction: "Count correction",
  damage: "Damage",
  expiry: "Expiry",
  found: "Found",
  reversal: "Reversal",
  other: "Other",
};

export const BALANCE_STATUS_LABELS: Record<BalanceStatus, string> = {
  OK: "OK",
  LOW: "Low",
  BELOW_SAFETY: "Below safety",
  OUT: "Out of stock",
  EMPTY: "Not stocked here",
};

export const PO_STATUS_LABELS: Record<POStatus, string> = {
  draft: "Draft",
  pending_approval: "Awaiting approval",
  approved: "Approved",
  ordered: "Ordered",
  partially_received: "Partly received",
  received: "Received",
  cancelled: "Cancelled",
};

export const REQUISITION_STATUS_LABELS: Record<RequisitionStatus, string> = {
  draft: "Draft",
  submitted: "Submitted",
  approved: "Approved",
  rejected: "Rejected",
  converted: "Converted to PO",
  cancelled: "Cancelled",
};

export const QUOTATION_STATUS_LABELS: Record<QuotationStatus, string> = {
  received: "Received",
  accepted: "Accepted",
  rejected: "Rejected",
};

export const PRODUCTION_STATUS_LABELS: Record<ProductionStatus, string> = {
  draft: "Draft",
  planned: "Planned",
  released: "Released",
  in_progress: "In progress",
  completed: "Completed",
  cancelled: "Cancelled",
};

export const ALERT_RULE_LABELS: Record<AlertRule, string> = {
  LOW_STOCK: "Low stock",
  BELOW_SAFETY: "Below safety stock",
  PO_OVERDUE: "Overdue purchase order",
};
