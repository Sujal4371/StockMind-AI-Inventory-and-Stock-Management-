"""Data types and schemas for the pure Digital Twin simulation engine (Phase 1 §9)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum
from typing import Any


class ModificationType(StrEnum):
    SUPPLIER_DELAY = "supplier_delay"
    DEMAND_CHANGE = "demand_change"
    SUPPLIER_UNAVAILABLE = "supplier_unavailable"
    PRICE_CHANGE = "price_change"
    CAPACITY_CHANGE = "capacity_change"
    URGENT_PRODUCTION_ORDER = "urgent_production_order"
    CANCEL_PO = "cancel_po"
    SWITCH_SUPPLIER = "switch_supplier"
    BUDGET_LIMIT = "budget_limit"
    ADD_VIRTUAL_PO = "add_virtual_po"
    RESCHEDULE_PRODUCTION_ORDER = "reschedule_production_order"


class DemandSource(StrEnum):
    ORDERS_ONLY = "orders_only"
    ORDERS_PLUS_FORECAST = "orders_plus_forecast"


class ReplenishmentPolicy(StrEnum):
    NONE = "none"
    REORDER_POINT = "reorder_point"


@dataclass(frozen=True)
class ItemSnapshot:
    item_id: str
    sku: str
    name: str
    uom: str
    category_id: str | None = None
    category_name: str | None = None
    is_active: bool = True


@dataclass(frozen=True)
class StockPolicySnapshot:
    item_id: str
    safety_stock: float = 0.0
    reorder_level: float = 0.0
    max_stock: float | None = None
    reorder_qty: float | None = None


@dataclass(frozen=True)
class SupplyLineSnapshot:
    line_id: str
    po_id: str
    po_number: str
    supplier_id: str
    item_id: str
    ordered_qty: float
    open_qty: float
    expected_date: date
    unit_price: float
    is_virtual: bool = False
    is_unapproved: bool = False


@dataclass(frozen=True)
class BOMComponentSnapshot:
    component_item_id: str
    qty_per_output: float
    scrap_pct: float = 0.0

    @property
    def per_unit_need(self) -> float:
        """n_{o,c} = qty_per_output * (1 + scrap% / 100)."""
        return self.qty_per_output * (1.0 + self.scrap_pct / 100.0)


@dataclass(frozen=True)
class BOMSnapshot:
    bom_id: str
    output_item_id: str
    output_quantity: float
    components: list[BOMComponentSnapshot] = field(default_factory=list)


@dataclass(frozen=True)
class ProductionOrderSnapshot:
    order_id: str
    number: str
    output_item_id: str
    quantity: float
    remaining_qty: float
    production_line_id: str
    planned_start_date: date
    planned_end_date: date
    priority: int = 1
    status: str = "planned"
    reserved_materials: dict[str, float] = field(default_factory=dict)
    is_virtual: bool = False


@dataclass(frozen=True)
class ProductionLineSnapshot:
    line_id: str
    name: str
    capacity_per_day: float
    working_days: list[int] = field(default_factory=lambda: [0, 1, 2, 3, 4, 5])  # Mon-Sat
    holidays: list[date] = field(default_factory=list)


@dataclass(frozen=True)
class SupplierCatalogueSnapshot:
    supplier_id: str
    item_id: str
    unit_price: float
    lead_time_days: int
    min_order_qty: float = 1.0
    order_multiple: float = 1.0
    weekly_capacity: float | None = None
    is_preferred: bool = False


@dataclass(frozen=True)
class SupplierHistorySnapshot:
    supplier_id: str
    delivery_count: int = 0
    on_time_rate: float | None = None
    median_lateness_days: float | None = None
    lateness_samples: list[int] = field(default_factory=list)


@dataclass(frozen=True)
class ForecastSnapshot:
    item_id: str
    # Map of ISO week string ("YYYY-Www") -> weekly forecasted demand quantity
    weekly_points: dict[str, float] = field(default_factory=dict)
    tier: str = "MEDIUM"


@dataclass(frozen=True)
class SnapshotData:
    as_of: datetime
    start_date: date
    content_hash: str
    org_id: str
    items: dict[str, ItemSnapshot] = field(default_factory=dict)
    opening_stocks: dict[str, float] = field(default_factory=dict)
    stock_policies: dict[str, StockPolicySnapshot] = field(default_factory=dict)
    supply_lines: list[SupplyLineSnapshot] = field(default_factory=list)
    boms: dict[str, BOMSnapshot] = field(default_factory=dict)  # keyed by output_item_id
    production_orders: list[ProductionOrderSnapshot] = field(default_factory=list)
    production_lines: dict[str, ProductionLineSnapshot] = field(default_factory=dict)
    suppliers: dict[str, str] = field(default_factory=dict)  # supplier_id -> supplier_name
    catalogue: list[SupplierCatalogueSnapshot] = field(default_factory=list)
    supplier_history: dict[str, SupplierHistorySnapshot] = field(default_factory=dict)
    forecasts: dict[str, ForecastSnapshot] = field(default_factory=dict)
    org_working_days: list[int] = field(default_factory=lambda: [0, 1, 2, 3, 4, 5])
    org_holidays: list[date] = field(default_factory=list)


@dataclass
class ScenarioModification:
    type: ModificationType
    # Parameters vary by type
    supplier_id: str | None = None
    delay_days: int | None = None
    po_ids: list[str] | None = None
    applies_to_new_orders: bool = True
    pct: float | None = None
    scope: str | None = None  # all, firm, forecast / open_po_lines, future_orders, both
    item_ids: list[str] | None = None
    category_ids: list[str] | None = None
    from_day: int | None = None
    to_day: int | None = None
    open_po_handling: str | None = None  # defer, cancel
    applies_to: str | None = None  # new_orders, open_pos_unreceived, both
    all: bool = False
    production_line_id: str | None = None
    item_id: str | None = None
    quantity: float | None = None
    start_day: int | None = None
    end_day: int | None = None
    priority: int = 1
    po_id: str | None = None
    from_supplier_id: str | None = None
    to_supplier_id: str | None = None
    order_day: int = 1
    amount: float | None = None
    include_committed: bool = False
    order_id: str | None = None
    new_start_day: int | None = None
    new_end_day: int | None = None
    new_priority: int | None = None
    new_line_id: str | None = None


@dataclass
class ScenarioOptions:
    demand_source: DemandSource = DemandSource.ORDERS_PLUS_FORECAST
    firm_fence_days: int = 14
    replenishment_policy: ReplenishmentPolicy = ReplenishmentPolicy.NONE
    include_unapproved_pos: bool = False
    overdue_po_rule: dict[str, Any] = field(
        default_factory=lambda: {"mode": "arrive_on_day", "day": 1}
    )
    expedite_premium_pct: float | None = None
    delay_penalty_per_order_day: float | None = None
    item_scope: dict[str, list[str]] | None = None


@dataclass
class ScenarioDefinition:
    name: str = "Scenario"
    description: str | None = None
    horizon_days: int = 30
    options: ScenarioOptions = field(default_factory=ScenarioOptions)
    modifications: list[ScenarioModification] = field(default_factory=list)


@dataclass(frozen=True)
class DailyItemRecord:
    date: date
    day: int
    opening: float
    receipts: float
    requested: float
    fulfilled: float
    gap: float
    closing: float
    safety_stock: float
    pab: float
    is_below_safety: bool


@dataclass(frozen=True)
class NetRequirementSchedulePoint:
    date: date
    cumulative_qty: float


@dataclass(frozen=True)
class NetRequirement:
    quantity: float
    first_needed_date: date | None
    schedule: list[NetRequirementSchedulePoint] = field(default_factory=list)
    quantity_incl_safety_stock: float = 0.0


@dataclass(frozen=True)
class ItemSimulationResult:
    item_id: str
    sku: str
    name: str
    uom: str
    opening_stock: float
    safety_stock: float
    reorder_level: float
    first_shortage_date: date | None
    shortage_days: int
    peak_daily_gap: float
    deferred_consumption_total: float
    net_requirement: NetRequirement
    safety_stock_violation_days: int
    closing_stock_end: float
    provenance: dict[str, Any] = field(
        default_factory=lambda: {
            "opening_stock": "VERIFIED",
            "projection": "SIMULATED",
            "demand": ["VERIFIED"],
        }
    )


@dataclass(frozen=True)
class OrderLimitingFactor:
    type: str  # "material" or "capacity"
    item_sku: str | None = None
    line_name: str | None = None
    blocked_days: int = 0
    units_lost: float = 0.0


@dataclass(frozen=True)
class OrderSimulationResult:
    order_id: str
    number: str
    item_sku: str
    quantity: float
    planned_start: date
    planned_end: date
    simulated_completion_date: date | None
    delay_days: int
    delay_is_lower_bound: bool
    units_completed_in_horizon: float
    limiting_factors: list[OrderLimitingFactor] = field(default_factory=list)
    is_virtual: bool = False


@dataclass(frozen=True)
class SimulationEvent:
    day: int
    date: date
    type: str  # "shortage_start", "order_late", "order_blocked", "po_receipt", etc.
    item_sku: str | None = None
    quantity: float | None = None
    message: str = ""


@dataclass(frozen=True)
class SupplierSimulationResult:
    supplier_id: str
    name: str
    open_receipts_in_horizon: int
    on_time_rate: float | None
    median_lateness_days: float | None
    history_count: int
    risk_flags: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class MitigationResult:
    id: str
    rule: str
    label: str
    description: str
    item_id: str
    supplier_id: str | None
    quantity: float
    order_date: date
    arrival_date: date
    estimated_cost: float
    feasibility: dict[str, bool]
    resolves: list[str]
    verify_with: str


@dataclass(frozen=True)
class SimulationSummary:
    items_simulated: int
    items_with_shortage: int
    earliest_shortage: dict[str, Any] | None
    total_net_requirement_items: int
    safety_stock_violation_item_days: int
    production_orders: dict[str, Any]
    costs: dict[str, Any]
    budget: dict[str, Any]
    provenance: str = "SIMULATED"


@dataclass(frozen=True)
class Assumption:
    code: str
    text: str
    source: str = "default"


@dataclass
class SimulationResult:
    run_id: str
    scenario_id: str | None
    status: str
    mode: str
    engine_version: str
    input_hash: str
    result_hash: str
    snapshot: dict[str, Any]
    horizon: dict[str, Any]
    summary: SimulationSummary
    items: list[ItemSimulationResult]
    production_orders: list[OrderSimulationResult]
    events: list[SimulationEvent]
    suppliers: list[SupplierSimulationResult]
    mitigations: list[MitigationResult]
    assumptions: list[Assumption]
    warnings: list[str]
    narrative: str
    daily_records: dict[str, list[DailyItemRecord]] | None = None
