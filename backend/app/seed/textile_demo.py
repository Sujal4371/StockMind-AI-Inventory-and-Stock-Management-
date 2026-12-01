"""Reproducible synthetic textile dataset (DATA-01).

`generate()` creates a demo organisation and replays `weeks` weeks of plant operations, one
day at a time, **through the same service functions the API uses**: purchase orders go
through submit → approve (by someone other than the buyer; high-value ones by the owner) →
mark ordered; goods arrive through goods receipts (only accepted quantity is stocked);
production orders are released, reserve stock and backflush components; sales and transfers
go through the stock ledger, which rejects negative stock. Business rules therefore hold for
the generated history exactly as they do for live data.

Reproducibility: every random draw comes from a `random.Random` stream named after the
entity it concerns (e.g. "demand:FG-SHP"), seeded from `seed`; iteration orders are sorted.
The same seed, weeks and end date give the same rows, which `fingerprint()` checks by hashing
their business content (ids and wall-clock timestamps excluded).

Labelling: every row in a table with a data_source column is 'synthetic'; the organisation
is flagged `is_demo`, and suppliers carry "(synthetic)" in their names.
"""

from __future__ import annotations

import logging
import math
import random
import uuid
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.alerts.service import evaluate_po_overdue
from app.auth.models import Organization, User
from app.core import clock
from app.core.crud import get_owned, org_today
from app.core.dbtypes import DataSource, q4
from app.core.deps import Principal
from app.core.numbering import next_number
from app.core.password_policy import password_problem
from app.core.permissions import UserRole, permissions_for
from app.core.security import hash_password
from app.database import SessionLocal, set_tenant
from app.inventory.ledger import Movement, post_movements
from app.inventory.models import (
    Category,
    InventoryBalance,
    Item,
    ItemType,
    ItemUomConversion,
    ReasonCode,
    TxnType,
    Uom,
    Warehouse,
)
from app.inventory.schemas import PolicyIn
from app.inventory.stock_router import set_policy
from app.platform.audit import record_audit
from app.procurement import purchase_orders as pos
from app.procurement.models import (
    POStatus,
    PriceSource,
    PurchaseOrder,
    PurchaseOrderLine,
    Quotation,
    QuotationLine,
    QuotationStatus,
    Supplier,
    SupplierItem,
    SupplierPriceHistory,
)
from app.procurement.receipts import receive
from app.procurement.schemas import POLineIn, ReceiptIn, ReceiptLineIn, SupplierItemIn
from app.procurement.suppliers import upsert_supplier_item
from app.production import service as production
from app.production.models import (
    OPEN_PRODUCTION_STATUSES,
    Bom,
    BomLine,
    Holiday,
    ProductionLine,
    ProductionOrder,
    ProductionOrderMaterial,
    ProductionStatus,
)
from app.production.requirements import per_unit_need
from app.seed import catalog
from app.seed.fingerprint import fingerprint

logger = logging.getLogger("stockmind.seed")

DEFAULT_ORG_NAME = "Shree Ganesh Textiles (Demo)"
DEFAULT_EMAIL_DOMAIN = "stockmind-demo.example.com"
TZ = ZoneInfo("Asia/Kolkata")
SYN = DataSource.SYNTHETIC
COUNT_UOMS = {"pcs", "cone", "roll", "pair", "dozen", "set", "box", "carton", "bag", "drum", "can"}
PURCHASED_TYPES = {"raw_material", "packaging", "consumable"}
ZERO = Decimal(0)
D = Decimal

# Alternative purchase units, so quotations can be compared per base unit.
CONVERSIONS: dict[str, tuple[str, str]] = {
    **{sku: ("bag", "50") for sku in ("YRN-CT20", "YRN-CT30", "YRN-CT40", "YRN-PC45", "YRN-PV30")},
    **{sku: ("drum", "25") for sku in ("DYE-RRD", "DYE-RBL", "DYE-RYL", "DYE-RBK", "DYE-DNV")},
    "CHM-SFT": ("can", "50"),
    "CHM-WET": ("can", "50"),
    "TRM-BTN11": ("box", "1000"),
    "TRM-THR40": ("carton", "24"),
}
PRICE_DRIFT_PER_QUARTER = {
    "Yarn": 0.018,
    "Dyes & chemicals": 0.009,
    "Trims": 0.006,
    "Packaging": 0.012,
    "Consumables": 0.01,
}


@dataclass
class SeedResult:
    org_id: uuid.UUID
    org_name: str
    admin_email: str
    user_emails: dict[str, str]
    start_date: date
    end_date: date
    weeks: int
    seed: int
    fingerprint: str
    counts: dict[str, int]


@dataclass
class Shipment:
    arrival: date
    po_id: uuid.UUID
    supplier: str
    lines: list[tuple[uuid.UUID, Decimal, Decimal]]  # (po line, quantity, rejected)
    reason: str | None = None
    seq: int = 0


@dataclass
class _Plan:
    """What the planner knows on a Monday."""

    free: dict[str, Decimal] = field(default_factory=dict)  # PLANT on hand − reserved
    on_order: dict[str, Decimal] = field(default_factory=dict)  # open PO quantity
    short: dict[str, Decimal] = field(default_factory=dict)  # open orders' unreserved need
    wip: dict[str, Decimal] = field(default_factory=dict)  # remaining on open prod. orders


def _qty(x: float, uom: str) -> Decimal:
    if uom in COUNT_UOMS:
        return D(max(0, int(round(x))))
    return q4(D(f"{max(0.0, x):.2f}"))


def _ceil_to(x: float, step: float) -> float:
    return math.ceil(x / step - 1e-9) * step


def _at(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=TZ)


class Generator:
    def __init__(self, db: AsyncSession, seed: int, weeks: int, end: date) -> None:
        self.db = db
        self.seed = seed
        self.weeks = weeks
        self.end = end
        monday = end - timedelta(days=end.weekday())
        self.start = monday - timedelta(weeks=weeks)
        self._rngs: dict[str, random.Random] = {}
        self.items = {s.sku: s for s in catalog.ITEMS}
        self.products = {p.sku: p for p in catalog.PRODUCTS}
        self.suppliers = {s.code: s for s in catalog.SUPPLIERS}
        self.item_id: dict[str, uuid.UUID] = {}
        self.sku_of: dict[uuid.UUID, str] = {}
        self.wh: dict[str, uuid.UUID] = {}
        self.sup_id: dict[str, uuid.UUID] = {}
        self.line_id: dict[str, uuid.UUID] = {}
        self.per_unit: dict[str, dict[str, Decimal]] = {}  # product → component → need
        self.offers: dict[str, list[tuple[str, Decimal, Decimal, Decimal, bool]]] = defaultdict(
            list
        )
        self.policy: dict[str, dict[str, Decimal]] = {}
        self.shipments: list[Shipment] = []
        self.events: list[tuple[date, int, str, tuple[Any, ...]]] = []  # (day, seq, kind, args)
        self._seq = 0
        self.holidays = {d for d, _ in catalog.HOLIDAYS}
        self.p: dict[str, Principal] = {}

    # ── Randomness ───────────────────────────────────────────────────────────

    def rng(self, stream: str) -> random.Random:
        if stream not in self._rngs:
            self._rngs[stream] = random.Random(f"stockmind-demo:{self.seed}:{stream}")
        return self._rngs[stream]

    def seq(self) -> int:
        self._seq += 1
        return self._seq

    # ── Demand model ─────────────────────────────────────────────────────────

    def week_index(self, day: date) -> int:
        return (day - self.start).days // 7

    def lam(self, sku: str, monday: date) -> float:
        """Expected weekly demand (synthetic ground truth) for a finished good."""
        spec = self.products[sku]
        mid = monday + timedelta(days=3)
        season = catalog.SEASON[spec.season][mid.month - 1]
        growth = (1 + catalog.ANNUAL_GROWTH) ** (self.week_index(monday) / 52)
        return spec.base_weekly_demand * season * growth

    def usage(self, monday: date, *, seasonal: bool = False) -> dict[str, float]:
        """Expected weekly use of every component, by exploding finished-good demand
        through the BOMs (greige fabric, then yarn)."""
        use: dict[str, float] = defaultdict(float)
        growth = (1 + catalog.ANNUAL_GROWTH) ** (self.week_index(monday) / 52)
        for sku, spec in sorted(self.products.items()):
            if spec.base_weekly_demand == 0:
                continue
            demand = self.lam(sku, monday) if seasonal else spec.base_weekly_demand * growth
            for comp, need in self.per_unit[sku].items():
                use[comp] += demand * float(need)
        for greige in sorted(s for s in self.products if s.startswith("GRG-")):
            for comp, need in self.per_unit[greige].items():
                use[comp] += use[greige] * float(need)
        for sku, weekly in catalog.CONSUMABLE_USE.items():
            use[sku] += weekly * growth
        return use

    # ── Setup ────────────────────────────────────────────────────────────────

    async def setup(self, org_name: str, email_domain: str, password: str) -> dict[str, str]:
        db = self.db
        org = Organization(
            name=org_name,
            slug=f"demo-{uuid.uuid5(uuid.NAMESPACE_DNS, email_domain).hex[:12]}",
            industry="Textiles (synthetic demo)",
            settings={},
            is_demo=True,
        )
        db.add(org)
        await db.flush()
        self.org_id = org.id
        await set_tenant(db, org.id)
        emails: dict[str, str] = {}
        for role, name, local in catalog.USERS:
            email = f"{local}@{email_domain}"
            if problem := password_problem(password, email):
                raise ValueError(f"Demo password rejected: {problem}")
            user = User(
                org_id=org.id,
                email=email,
                password_hash=hash_password(password),
                full_name=f"{name} (synthetic)",
                role=UserRole(role),
                password_changed_at=datetime.now(TZ),
            )
            db.add(user)
            await db.flush()
            emails[local] = email
            principal = Principal(
                user=user, session_id=None, via_cookie=False, permissions=permissions_for(role)
            )
            self.p[local] = principal
        await self._master_data()
        await db.commit()
        return emails

    async def record_seed(self) -> None:
        """Audit the generation itself, at the real time it finished."""
        await record_audit(
            self.db,
            org_id=self.org_id,
            user_id=self.p["admin"].user_id,
            actor_type="system",
            action="demo.seed",
            entity_type="organization",
            entity_id=self.org_id,
            after={"seed": self.seed, "weeks": self.weeks, "end_date": self.end.isoformat()},
        )
        await self.db.commit()

    async def _master_data(self) -> None:
        db, org_id = self.db, self.org_id
        uoms = {
            u.code: u.id
            for u in (await db.execute(select(Uom).where(Uom.org_id.is_(None)))).scalars()
        }
        # Categories (paths "A / B")
        cat_ids: dict[str, uuid.UUID] = {}
        for path in sorted({s.category for s in catalog.ITEMS}):
            parts = [p.strip() for p in path.split("/")]
            for depth in range(1, len(parts) + 1):
                sub = " / ".join(parts[:depth])
                if sub not in cat_ids:
                    parent = cat_ids.get(" / ".join(parts[: depth - 1])) if depth > 1 else None
                    cat = Category(org_id=org_id, parent_id=parent, name=parts[depth - 1])
                    db.add(cat)
                    await db.flush()
                    cat_ids[sub] = cat.id
        for spec in catalog.ITEMS:
            item = Item(
                org_id=org_id,
                sku=spec.sku,
                name=spec.name,
                item_type=ItemType(spec.item_type),
                category_id=cat_ids[spec.category],
                base_uom_id=uoms[spec.uom],
                standard_cost=D(spec.cost),
                data_source=SYN,
                created_by=self.p["admin"].user_id,
            )
            db.add(item)
            await db.flush()
            self.item_id[spec.sku] = item.id
            self.sku_of[item.id] = spec.sku
        for sku, (uom, factor) in sorted(CONVERSIONS.items()):
            db.add(
                ItemUomConversion(
                    org_id=org_id,
                    item_id=self.item_id[sku],
                    uom_id=uoms[uom],
                    factor_to_base=D(factor),
                )
            )
        for code, name, address in catalog.WAREHOUSES:
            wh = Warehouse(org_id=org_id, code=code, name=name, address=address, data_source=SYN)
            db.add(wh)
            await db.flush()
            self.wh[code] = wh.id
        for code, name, cap, days in catalog.LINES:
            line = ProductionLine(
                org_id=org_id,
                code=code,
                name=name,
                capacity_units_per_day=D(cap),
                working_days=list(days),
                data_source=SYN,
            )
            db.add(line)
            await db.flush()
            self.line_id[code] = line.id
        for day, name in catalog.HOLIDAYS:
            if self.start <= day <= self.end + timedelta(days=120):
                db.add(Holiday(org_id=org_id, date=day, name=f"{name} (synthetic calendar)"))
        # BOMs: version 1, active
        for sku, spec in sorted(self.products.items()):
            bom = Bom(
                org_id=org_id,
                item_id=self.item_id[sku],
                version=1,
                output_quantity=D(1),
                is_active=True,
                notes="Synthetic recipe",
                data_source=SYN,
                created_by=self.p["production"].user_id,
            )
            db.add(bom)
            await db.flush()
            self.per_unit[sku] = {}
            for n, (comp, qty, scrap) in enumerate(spec.bom, start=1):
                db.add(
                    BomLine(
                        org_id=org_id,
                        bom_id=bom.id,
                        line_no=n,
                        component_item_id=self.item_id[comp],
                        qty_per_output=D(qty),
                        scrap_pct=D(scrap),
                    )
                )
                self.per_unit[sku][comp] = per_unit_need(D(qty), D(1), D(scrap))
        await db.flush()
        # Suppliers and catalogue
        for n, spec in enumerate(catalog.SUPPLIERS, start=1):
            sup = Supplier(
                org_id=org_id,
                code=spec.code,
                name=spec.name,
                gstin=spec.gstin,
                contact_name="Sales desk (synthetic)",
                email=f"sales.{spec.code.lower()}@example.com",
                phone=f"+91 20 5550 {100 + n:04d}",
                address=f"{spec.city} (synthetic address)",
                payment_terms_days=spec.payment_terms_days,
                default_lead_time_days=spec.lead_time_days,
                notes="Synthetic supplier for the demo dataset; not a real company.",
                data_source=SYN,
                created_by=self.p["buyer"].user_id,
            )
            db.add(sup)
            await db.flush()
            self.sup_id[spec.code] = sup.id
            for sku, price, moq, multiple, preferred in spec.offers:
                self.offers[sku].append((spec.code, D(price), D(moq), D(multiple), preferred))
                await upsert_supplier_item(
                    db,
                    self.p["buyer"],
                    sup,
                    await get_owned(db, Item, org_id, self.item_id[sku], "Item"),
                    SupplierItemIn(
                        unit_price=D(price),
                        moq_base=D(moq),
                        order_multiple_base=D(multiple),
                        lead_time_days=spec.lead_time_days,
                        is_preferred=preferred,
                        valid_from=self.start,
                    ),
                    audit=False,
                )

    # ── Helpers that read current state ──────────────────────────────────────

    async def free_stock(self, wh: str) -> dict[str, Decimal]:
        rows = await self.db.execute(
            select(
                InventoryBalance.item_id, InventoryBalance.on_hand - InventoryBalance.reserved
            ).where(
                InventoryBalance.org_id == self.org_id, InventoryBalance.warehouse_id == self.wh[wh]
            )
        )
        return {self.sku_of[i]: q for i, q in rows}

    async def plan_state(self) -> _Plan:
        db, org_id = self.db, self.org_id
        state = _Plan(free=await self.free_stock("PLANT"))
        line = PurchaseOrderLine
        open_qty = line.qty_ordered - line.qty_accepted - line.qty_cancelled
        rows = await db.execute(
            select(line.item_id, func.sum(open_qty))
            .join(
                PurchaseOrder, and_(PurchaseOrder.id == line.po_id, PurchaseOrder.org_id == org_id)
            )
            .where(
                line.org_id == org_id,
                PurchaseOrder.status.in_(
                    [
                        POStatus.PENDING_APPROVAL,
                        POStatus.APPROVED,
                        POStatus.ORDERED,
                        POStatus.PARTIALLY_RECEIVED,
                    ]
                ),
                open_qty > 0,
            )
            .group_by(line.item_id)
        )
        state.on_order = {self.sku_of[i]: q for i, q in rows}
        m = ProductionOrderMaterial
        rows = await db.execute(
            select(
                m.item_id, func.sum(func.greatest(m.gross_qty - m.issued_qty - m.reserved_qty, 0))
            )
            .join(ProductionOrder, ProductionOrder.id == m.production_order_id)
            .where(m.org_id == org_id, ProductionOrder.status.in_(list(OPEN_PRODUCTION_STATUSES)))
            .group_by(m.item_id)
        )
        state.short = {self.sku_of[i]: q for i, q in rows}
        rows = await db.execute(
            select(
                ProductionOrder.item_id,
                func.sum(ProductionOrder.quantity - ProductionOrder.quantity_completed),
            )
            .where(
                ProductionOrder.org_id == org_id,
                ProductionOrder.status.in_(list(OPEN_PRODUCTION_STATUSES)),
            )
            .group_by(ProductionOrder.item_id)
        )
        state.wip = {self.sku_of[i]: q for i, q in rows}
        return state

    async def post(self, movements: list[Movement], user: str = "stores") -> None:
        if movements:
            await post_movements(self.db, self.org_id, self.p[user].user_id, movements)

    # ── Policies ─────────────────────────────────────────────────────────────

    def _lead_weeks(self, sku: str) -> float:
        code = self.preferred_supplier(sku)
        s = self.suppliers[code]
        return (s.lead_time_days + (1 - s.on_time_p) * s.late_mean_days) / 7

    def preferred_supplier(self, sku: str) -> str:
        return next(code for code, *_, preferred in self.offers[sku] if preferred)

    async def set_policies(self, monday: date) -> None:
        use = self.usage(monday)
        for sku in sorted(self.items):
            spec = self.items[sku]
            weekly = use.get(sku, 0.0)
            if spec.item_type in PURCHASED_TYPES and sku in self.offers:
                _, _, moq, multiple, _ = next(o for o in self.offers[sku] if o[4])
                order = max(weekly * 6, float(moq))
                order = _ceil_to(order, float(multiple))
                reorder = weekly * (self._lead_weeks(sku) + 1.5)
                levels = {
                    "reorder_level": _qty(reorder, spec.uom),
                    "safety_stock": _qty(weekly, spec.uom),
                    "max_stock": _qty(reorder + order * 1.2, spec.uom),
                    "reorder_qty": _qty(order, spec.uom),
                }
                wh = "PLANT"
            elif spec.item_type == "semi_finished":
                levels = {
                    "reorder_level": _qty(weekly * 1.0, spec.uom),
                    "safety_stock": _qty(weekly * 0.5, spec.uom),
                    "max_stock": None,
                    "reorder_qty": None,
                }
                wh = "PLANT"
            elif spec.item_type == "finished_good":
                weekly = self.products[sku].base_weekly_demand * (
                    (1 + catalog.ANNUAL_GROWTH) ** (self.week_index(monday) / 52)
                )
                levels = {
                    "reorder_level": _qty(weekly * 1.5, spec.uom),
                    "safety_stock": _qty(weekly * 0.75, spec.uom),
                    "max_stock": None,
                    "reorder_qty": None,
                }
                wh = "DISPATCH"
            else:
                continue
            self.policy[sku] = {k: v for k, v in levels.items() if v is not None}
            if levels["reorder_qty"] is not None and levels["reorder_qty"] <= 0:
                levels["reorder_qty"] = None
            await set_policy(
                self.db,
                self.p["stores"],
                PolicyIn(item_id=self.item_id[sku], warehouse_id=self.wh[wh], **levels),
                audit=False,
            )

    async def opening_balances(self, day: date) -> None:
        use = self.usage(day)
        moves = []
        for sku in sorted(self.items):
            spec = self.items[sku]
            if spec.item_type == "finished_good":
                qty, wh = _qty(self.lam(sku, day) * 2, spec.uom), "DISPATCH"
            elif spec.item_type == "semi_finished":
                qty, wh = _qty(use[sku] * 1.5, spec.uom), "PLANT"
            elif sku in self.policy:
                pol = self.policy[sku]
                qty = _qty(
                    float(pol["reorder_level"]) + float(pol.get("reorder_qty", 0)) * 0.5, spec.uom
                )
                wh = "PLANT"
            else:
                continue
            if qty > 0:
                moves.append(
                    Movement(
                        self.item_id[sku],
                        self.wh[wh],
                        TxnType.OPENING_BALANCE,
                        qty,
                        occurred_at=_at(day, 7),
                        notes="Opening stock (synthetic)",
                        data_source=SYN,
                    )
                )
        await self.post(moves)

    # ── Daily routines ───────────────────────────────────────────────────────

    async def transfers(self, day: date) -> None:
        free = await self.free_stock("PLANT")
        moves = []
        for sku in sorted(s for s in self.items if self.items[s].item_type == "finished_good"):
            qty = free.get(sku, ZERO)
            if qty > 0:
                group = uuid.uuid5(self.org_id, f"transfer:{sku}:{day.isoformat()}")
                common = {
                    "occurred_at": _at(day, 8),
                    "transfer_group_id": group,
                    "notes": "Weekly move to dispatch",
                    "data_source": SYN,
                }
                moves += [
                    Movement(
                        self.item_id[sku], self.wh["PLANT"], TxnType.TRANSFER_OUT, qty, **common
                    ),
                    Movement(
                        self.item_id[sku], self.wh["DISPATCH"], TxnType.TRANSFER_IN, qty, **common
                    ),
                ]
        await self.post(moves)

    async def consumables(self, day: date) -> None:
        free = await self.free_stock("PLANT")
        growth = (1 + catalog.ANNUAL_GROWTH) ** (self.week_index(day) / 52)
        moves = []
        for sku, weekly in sorted(catalog.CONSUMABLE_USE.items()):
            want = weekly * growth * max(0.3, self.rng(f"consumable:{sku}").gauss(1.0, 0.15))
            qty = min(_qty(want, self.items[sku].uom), free.get(sku, ZERO))
            if qty > 0:
                moves.append(
                    Movement(
                        self.item_id[sku],
                        self.wh["PLANT"],
                        TxnType.ISSUE,
                        qty,
                        occurred_at=_at(day, 8, 30),
                        reference_type="other",
                        notes="Issued to shop floor (maintenance)",
                        data_source=SYN,
                    )
                )
        await self.post(moves)

    async def cycle_count(self, day: date) -> None:
        r = self.rng("cycle-count")
        free = await self.free_stock("PLANT")
        candidates = sorted(s for s in self.policy if self.items[s].item_type in PURCHASED_TYPES)
        moves = []
        for sku in r.sample(candidates, 3):
            uom = self.items[sku].uom
            on_hand = float(free.get(sku, ZERO))
            delta = _qty(on_hand * r.uniform(0.002, 0.015), uom)
            if delta <= 0:
                continue
            down = r.random() < 0.6
            if down and free.get(sku, ZERO) < delta:
                continue
            moves.append(
                Movement(
                    self.item_id[sku],
                    self.wh["PLANT"],
                    TxnType.ADJUSTMENT_OUT if down else TxnType.ADJUSTMENT_IN,
                    delta,
                    occurred_at=_at(day, 9),
                    reason_code=ReasonCode.COUNT_CORRECTION,
                    notes="Monthly cycle count",
                    data_source=SYN,
                )
            )
        await self.post(moves)

    async def sales(self, day: date) -> None:
        monday = day - timedelta(days=day.weekday())
        free = await self.free_stock("DISPATCH")
        moves = []
        for sku in sorted(s for s in self.products if self.products[s].base_weekly_demand):
            lam = self.lam(sku, monday)
            demand = max(0, int(round(self.rng(f"demand:{sku}").gauss(lam, math.sqrt(lam) * 1.3))))
            qty = min(D(demand), free.get(sku, ZERO))
            if qty > 0:
                moves.append(
                    Movement(
                        self.item_id[sku],
                        self.wh["DISPATCH"],
                        TxnType.ISSUE,
                        qty,
                        occurred_at=_at(day, 17),
                        reference_type="sales",
                        notes=f"Weekly dispatch to distributors (demand {demand})",
                        data_source=SYN,
                    )
                )
        await self.post(moves)

    # ── Production ───────────────────────────────────────────────────────────

    async def plan_production(self, day: date) -> None:
        db, org_id = self.db, self.org_id
        state = await self.plan_state()
        dispatch = await self.free_stock("DISPATCH")
        new_orders: list[tuple[str, Decimal]] = []
        for sku in sorted(s for s in self.products if self.products[s].base_weekly_demand):
            spec = self.products[sku]
            lam = self.lam(sku, day)
            projected = float(
                dispatch.get(sku, ZERO) + state.free.get(sku, ZERO) + state.wip.get(sku, ZERO)
            )
            if projected < 1.8 * lam:
                qty = _ceil_to(4.0 * lam - projected, spec.batch)
                new_orders.append((sku, D(int(qty))))
        use = self.usage(day, seasonal=True)
        extra_need: dict[str, float] = defaultdict(float)
        for sku, qty in new_orders:
            for comp, need in self.per_unit[sku].items():
                extra_need[comp] += float(qty * need)
        for sku in sorted(s for s in self.products if s.startswith("GRG-")):
            spec = self.products[sku]
            projected = (
                float(
                    state.free.get(sku, ZERO)
                    + state.wip.get(sku, ZERO)
                    - state.short.get(sku, ZERO)
                )
                - extra_need[sku]
            )
            if projected < 1.2 * use[sku]:
                qty = _ceil_to(3.2 * use[sku] - projected, spec.batch)
                new_orders.insert(0, (sku, D(int(qty))))
        for sku, qty in new_orders:
            spec = self.products[sku]
            order = ProductionOrder(
                org_id=org_id,
                number=await next_number(db, org_id, "production_order", day),
                item_id=self.item_id[sku],
                line_id=self.line_id[spec.line],
                warehouse_id=self.wh["PLANT"],
                quantity=qty,
                planned_start=day,
                planned_end=day + timedelta(days=5),
                priority=2 if sku.startswith("GRG-") else 3,
                status=ProductionStatus.PLANNED,
                notes="Weekly replenishment plan (synthetic)",
                data_source=SYN,
                created_by=self.p["production"].user_id,
            )
            db.add(order)
            await db.flush()
            await production.release(db, self.p["production"], order)

    def _capacity(self, line: str, monday: date) -> Decimal:
        _, _, cap, days = next(ln for ln in catalog.LINES if ln[0] == line)
        working = sum(
            1
            for i in range(7)
            if (monday + timedelta(days=i)).isoweekday() in days
            and monday + timedelta(days=i) not in self.holidays
        )
        return D(cap) * working

    async def run_production(self, day: date) -> None:
        db, org_id = self.db, self.org_id
        monday = day - timedelta(days=day.weekday())
        for line_code in ("L-WEAVE", "L-STITCH", "L-HOME"):
            capacity = self._capacity(line_code, monday)
            orders = list(
                (
                    await db.execute(
                        select(ProductionOrder)
                        .where(
                            ProductionOrder.org_id == org_id,
                            ProductionOrder.line_id == self.line_id[line_code],
                            ProductionOrder.status.in_(
                                [ProductionStatus.RELEASED, ProductionStatus.IN_PROGRESS]
                            ),
                        )
                        .order_by(
                            ProductionOrder.priority,
                            ProductionOrder.planned_start,
                            ProductionOrder.number,
                        )
                        .with_for_update()
                    )
                ).scalars()
            )
            for order in orders:
                remaining = order.quantity - order.quantity_completed
                units = min(remaining, capacity, await self._material_limit(order))
                units = D(int(units))
                if units > 0:
                    await production.report_output(
                        db,
                        self.p["production"],
                        order,
                        units,
                        backflush=True,
                        occurred_at=_at(day, 15),
                        notes="Weekly production run",
                        data_source=SYN,
                    )
                    capacity -= units
                if order.status in (ProductionStatus.COMPLETED, ProductionStatus.CANCELLED):
                    continue
                if (day - order.planned_start).days >= 14:
                    if order.quantity_completed == 0 and order.status == ProductionStatus.RELEASED:
                        await production.cancel(
                            db,
                            self.p["production"],
                            order,
                            "Not started: materials short (synthetic)",
                        )
                    else:
                        await production.complete(
                            db,
                            self.p["production"],
                            order,
                            "Short-closed after two weeks (synthetic)",
                        )

    async def _material_limit(self, order: ProductionOrder) -> Decimal:
        mats = (await production.order_materials(self.db, self.org_id, [order.id]))[order.id]
        if not mats:
            return ZERO
        rows = await self.db.execute(
            select(
                InventoryBalance.item_id, InventoryBalance.on_hand - InventoryBalance.reserved
            ).where(
                InventoryBalance.org_id == self.org_id,
                InventoryBalance.warehouse_id == order.warehouse_id,
                InventoryBalance.item_id.in_([m.item_id for m in mats]),
            )
        )
        free = {i: max(q, ZERO) for i, q in rows}
        limit: Decimal | None = None
        for m in mats:
            avail = m.reserved_qty + free.get(m.item_id, ZERO)
            units = D(int(avail / m.qty_per_unit))
            while units > 0 and q4(m.qty_per_unit * units) > avail:
                units -= 1
            limit = units if limit is None else min(limit, units)
        return limit or ZERO

    # ── Procurement ──────────────────────────────────────────────────────────

    async def plan_purchases(self, day: date) -> None:
        """Reorder-point purchasing with joint replenishment: when one item from a supplier
        hits its reorder point, that supplier's other items close to theirs join the PO."""
        state = await self.plan_state()
        position: dict[str, Decimal] = {}
        for sku in sorted(self.policy):
            if self.items[sku].item_type in PURCHASED_TYPES and sku in self.offers:
                position[sku] = (
                    state.free.get(sku, ZERO)
                    + state.on_order.get(sku, ZERO)
                    - state.short.get(sku, ZERO)
                )
        chosen: dict[str, str] = {}
        for sku, pos_ in position.items():
            if pos_ > self.policy[sku]["reorder_level"]:
                continue
            supplier = self.preferred_supplier(sku)
            alternates = sorted(code for code, *_, preferred in self.offers[sku] if not preferred)
            r = self.rng(f"sourcing:{sku}")
            if alternates and r.random() < 0.15:
                supplier = r.choice(alternates)
            chosen[sku] = supplier
        ordering = set(chosen.values())
        for sku, pos_ in position.items():
            preferred = self.preferred_supplier(sku)
            if sku not in chosen and preferred in ordering:
                if pos_ <= self.policy[sku]["reorder_level"] * D("1.4"):
                    chosen[sku] = preferred
        by_supplier: dict[str, list[tuple[str, Decimal]]] = defaultdict(list)
        for sku in sorted(chosen):
            supplier, pol = chosen[sku], self.policy[sku]
            _, _, moq, multiple, _ = next(o for o in self.offers[sku] if o[0] == supplier)
            qty = max(pol["reorder_qty"], moq, pol["reorder_level"] - position[sku])
            qty = D(_ceil_to(float(qty), float(multiple)))
            by_supplier[supplier].append((sku, _qty(float(qty), self.items[sku].uom)))
        for code in sorted(by_supplier):
            await self._place_po(day, code, by_supplier[code])

    async def _place_po(self, day: date, code: str, lines: list[tuple[str, Decimal]]) -> None:
        db, buyer = self.db, self.p["buyer"]
        spec = self.suppliers[code]
        r = self.rng(f"supplier:{code}")
        supplier = await get_owned(db, Supplier, self.org_id, self.sup_id[code], "Supplier")
        promised = day + timedelta(days=spec.lead_time_days)
        if promised.isoweekday() == 7:  # nobody promises a Sunday delivery
            promised += timedelta(days=1)
        po = await pos.create_po(
            db,
            buyer,
            supplier,
            promised,
            [POLineIn(item_id=self.item_id[sku], quantity=qty) for sku, qty in lines],
            notes="Reorder-point replenishment (synthetic)",
            data_source=SYN,
            on=day,
        )
        await pos.submit(db, buyer, po)
        threshold = (await pos.org_settings(db, self.org_id)).po_approval_threshold_inr
        approver = self.p["owner"] if po.total_amount > threshold else self.p["purchase.head"]
        if r.random() < 0.04:
            await pos.reject(db, approver, po, "Quantities above plan; please revise")
            await pos.submit(db, buyer, po)
        await pos.approve(db, approver, po, None)
        if r.random() < 0.02:
            await pos.cancel(db, buyer, po, "Requirement merged into the next order", as_of=day)
            return
        await pos.mark_ordered(db, buyer, po, order_date=day, as_of=day)
        po_lines = (await pos.po_lines(db, self.org_id, [po.id]))[po.id]

        # Delivery behaviour, drawn now so it doesn't depend on later events.
        roll = r.random()  # on_time_p includes the early deliveries
        if roll < spec.early_p:
            lateness = -r.randint(1, 2)
        elif roll < spec.on_time_p:
            lateness = 0
        else:
            lateness = min(30, 1 + int(r.expovariate(1 / spec.late_mean_days)))
        arrival = promised + timedelta(days=lateness)
        if arrival.isoweekday() == 7:
            arrival += timedelta(days=1)
        quantities = [
            (ln.id, ln.qty_ordered, self.items[self.sku_of[ln.item_id]].uom) for ln in po_lines
        ]
        if lateness > 7 and promised + timedelta(days=2) < arrival:
            for line_id, _, _ in quantities:
                self._event(promised + timedelta(days=2), "redate", po.id, line_id, arrival)
        if r.random() < spec.partial_p:
            share = r.uniform(0.5, 0.85)
            first = [(lid, _qty(float(q) * share, u)) for lid, q, u in quantities]
            rest = [(lid, q - f) for (lid, q, _), (_, f) in zip(quantities, first, strict=True)]
            self._ship(arrival, po.id, code, first, r, spec.reject_p)
            if r.random() < 0.15:  # the supplier never sends the rest
                self._event(arrival + timedelta(days=14), "short_close", po.id)
            else:
                self._ship(
                    arrival + timedelta(days=r.randint(3, 10)), po.id, code, rest, r, spec.reject_p
                )
        else:
            self._ship(
                arrival, po.id, code, [(lid, q) for lid, q, _ in quantities], r, spec.reject_p
            )

    def _ship(
        self,
        arrival: date,
        po_id: uuid.UUID,
        code: str,
        quantities: list[tuple[uuid.UUID, Decimal]],
        r: random.Random,
        reject_p: float,
    ) -> None:
        quantities = [(lid, q) for lid, q in quantities if q > 0]
        if not quantities:
            return
        if arrival.isoweekday() == 7:
            arrival += timedelta(days=1)
        rejected: dict[uuid.UUID, Decimal] = {}
        reason = None
        if r.random() < reject_p:
            reason = r.choice(catalog.REJECTION_REASONS)
            share = r.uniform(0.01, 0.06)
            for lid, q in quantities:
                rej = (
                    D(int(q * D(str(share)))) if q == q.to_integral() else q4(q * D(f"{share:.4f}"))
                )
                if 0 < rej < q:
                    rejected[lid] = rej
            if rejected and r.random() < 0.6:  # the supplier replaces rejected goods
                self._ship(
                    arrival + timedelta(days=r.randint(5, 12)),
                    po_id,
                    code,
                    sorted(rejected.items(), key=lambda kv: str(kv[0])),
                    r,
                    0.0,
                )
            elif rejected:
                self._event(arrival + timedelta(days=14), "short_close", po_id)
        self.shipments.append(
            Shipment(
                arrival,
                po_id,
                code,
                [(lid, q, rejected.get(lid, ZERO)) for lid, q in quantities],
                reason,
                self.seq(),
            )
        )

    def _event(self, day: date, kind: str, *args: Any) -> None:
        self.events.append((day, self.seq(), kind, args))

    async def receipts(self, day: date) -> None:
        due = sorted((s for s in self.shipments if s.arrival == day), key=lambda s: s.seq)
        self.shipments = [s for s in self.shipments if s.arrival != day]
        for n, s in enumerate(due, start=1):
            po = await get_owned(
                self.db, PurchaseOrder, self.org_id, s.po_id, "Purchase order", for_update=True
            )
            if po.status not in pos.OPEN_FOR_RECEIPT:
                continue
            data = ReceiptIn(
                warehouse_id=self.wh["PLANT"],
                receipt_date=day,
                delivery_note_ref=f"DN-{s.supplier}-{day.strftime('%y%m%d')}-{n}",
                lines=[
                    ReceiptLineIn(
                        po_line_id=lid,
                        qty_received=q,
                        qty_accepted=q - rej,
                        qty_rejected=rej,
                        rejection_reason=s.reason if rej > 0 else None,
                    )
                    for lid, q, rej in s.lines
                ],
            )
            await receive(self.db, self.p["stores"], po, data, today=day, data_source=SYN)

    async def run_events(self, day: date) -> None:
        due = sorted((e for e in self.events if e[0] == day), key=lambda e: e[1])
        self.events = [e for e in self.events if e[0] != day]
        for _, _, kind, args in due:
            po = await get_owned(
                self.db, PurchaseOrder, self.org_id, args[0], "Purchase order", for_update=True
            )
            if kind == "short_close" and po.status == POStatus.PARTIALLY_RECEIVED:
                await pos.close_short(
                    self.db, self.p["buyer"], po, "Supplier won't ship the balance", as_of=day
                )
            elif kind == "redate" and po.status in pos.OPEN_FOR_RECEIPT:
                await pos.revise_expected_date(
                    self.db,
                    self.p["buyer"],
                    po,
                    args[1],
                    args[2],
                    "Supplier advised a delay",
                    as_of=day,
                )

    async def revise_prices(self, day: date) -> None:
        for code in sorted(self.suppliers):
            supplier = await get_owned(
                self.db, Supplier, self.org_id, self.sup_id[code], "Supplier"
            )
            rows = list(
                (
                    await self.db.execute(
                        select(SupplierItem)
                        .where(
                            SupplierItem.org_id == self.org_id,
                            SupplierItem.supplier_id == supplier.id,
                        )
                        .order_by(SupplierItem.item_id)
                    )
                ).scalars()
            )
            for si in sorted(rows, key=lambda x: self.sku_of[x.item_id]):
                sku = self.sku_of[si.item_id]
                group = self.items[sku].category.split(" / ")[0]
                drift = PRICE_DRIFT_PER_QUARTER.get(group, 0.01)
                factor = 1 + drift + self.rng(f"price:{code}:{sku}").gauss(0, 0.015)
                new_price = q4(si.unit_price * D(f"{factor:.6f}"))
                await upsert_supplier_item(
                    self.db,
                    self.p["buyer"],
                    supplier,
                    await get_owned(self.db, Item, self.org_id, si.item_id, "Item"),
                    SupplierItemIn(
                        version=si.version,
                        supplier_sku=si.supplier_sku,
                        purchase_uom_id=si.purchase_uom_id,
                        conversion_to_base=si.conversion_to_base,
                        unit_price=new_price,
                        moq_base=si.moq_base,
                        order_multiple_base=si.order_multiple_base,
                        lead_time_days=si.lead_time_days,
                        capacity_per_week_base=si.capacity_per_week_base,
                        is_preferred=si.is_preferred,
                        valid_from=day,
                        is_active=si.is_active,
                    ),
                    audit=False,
                )

    async def quotations(self, day: date) -> None:
        """A round of quotations near the end of the history, for the comparison screen.
        Prices are quoted relative to each supplier's current catalogue price."""
        db, org_id = self.db, self.org_id
        uoms = {
            u.code: u.id
            for u in (await db.execute(select(Uom).where(Uom.org_id.is_(None)))).scalars()
        }
        plan = [
            ("YRN-CT30", "IND-SPIN", 1.00, 30),
            ("YRN-CT30", "GOD-FIB", 0.985, 30),
            ("YRN-PC45", "GOD-FIB", 1.01, 21),
            ("YRN-PC45", "IND-SPIN", 0.995, 7),
            ("DYE-RBK", "RANG-DYE", 1.00, 45),
            ("DYE-RBK", "SAB-CHEM", 0.97, 45),
            ("CHM-FIX", "SAB-CHEM", 1.02, 30),
            ("CHM-FIX", "RANG-DYE", 1.04, 30),
        ]
        by_supplier: dict[str, list[tuple[str, float, int]]] = defaultdict(list)
        for sku, code, rel, valid in plan:
            by_supplier[code].append((sku, rel, valid))
        for code in sorted(by_supplier):
            r = self.rng(f"quote:{code}")
            valid_days = min(v for _, _, v in by_supplier[code])
            quote = Quotation(
                org_id=org_id,
                number=await next_number(db, org_id, "quotation", day),
                supplier_id=self.sup_id[code],
                supplier_reference=f"{code}/Q/{day.strftime('%y%m')}",
                quote_date=day,
                valid_until=day + timedelta(days=valid_days),
                notes="Synthetic quotation",
                data_source=SYN,
                created_by=self.p["buyer"].user_id,
            )
            db.add(quote)
            await db.flush()
            for n, (sku, rel, _) in enumerate(by_supplier[code], start=1):
                si = (
                    await db.execute(
                        select(SupplierItem).where(
                            SupplierItem.org_id == org_id,
                            SupplierItem.supplier_id == self.sup_id[code],
                            SupplierItem.item_id == self.item_id[sku],
                        )
                    )
                ).scalar_one()
                base_price = q4(si.unit_price * D(f"{rel * r.uniform(0.995, 1.005):.6f}"))
                uom, factor = CONVERSIONS.get(sku, (self.items[sku].uom, "1"))
                db.add(
                    QuotationLine(
                        org_id=org_id,
                        quotation_id=quote.id,
                        line_no=n,
                        item_id=self.item_id[sku],
                        quantity=D(20) if factor != "1" else D(500),
                        uom_id=uoms[uom],
                        uom_factor=D(factor),
                        unit_price=q4(base_price * D(factor)),
                        unit_price_base=base_price,
                        lead_time_days=si.lead_time_days,
                        moq_base=si.moq_base,
                    )
                )
            if code == "RANG-DYE":  # accepted: its prices go on record
                quote.status = QuotationStatus.ACCEPTED
                await db.flush()
                for ln in (
                    await db.execute(
                        select(QuotationLine).where(QuotationLine.quotation_id == quote.id)
                    )
                ).scalars():
                    db.add(
                        SupplierPriceHistory(
                            org_id=org_id,
                            supplier_id=quote.supplier_id,
                            item_id=ln.item_id,
                            unit_price=ln.unit_price_base,
                            effective_date=day,
                            source=PriceSource.QUOTATION,
                            source_id=quote.id,
                        )
                    )

    async def open_desk(self, day: date) -> None:
        """Work in progress on the last day, so the demo has something to act on: a draft
        PO, a high-value PO waiting for the owner's approval, and an approved PO not yet
        sent to the supplier."""
        db, buyer = self.db, self.p["buyer"]

        async def draft(code: str, lines: list[tuple[str, str]], note: str) -> PurchaseOrder:
            spec = self.suppliers[code]
            expected = day + timedelta(days=spec.lead_time_days)
            if expected.isoweekday() == 7:
                expected += timedelta(days=1)
            supplier = await get_owned(db, Supplier, self.org_id, self.sup_id[code], "Supplier")
            return await pos.create_po(
                db,
                buyer,
                supplier,
                expected,
                [POLineIn(item_id=self.item_id[sku], quantity=D(q)) for sku, q in lines],
                notes=f"{note} (synthetic)",
                data_source=SYN,
                on=day,
            )

        await draft("KALP-TRM", [("TRM-ZIP18", "2000"), ("TRM-BTN11", "20000")], "Festive top-up")
        pending = await draft("GOD-FIB", [("YRN-PC45", "3000")], "Bed-linen season build")
        await pos.submit(db, buyer, pending)
        approved = await draft("SAHY-PKG", [("PKG-CTN", "600")], "Carton buffer")
        await pos.submit(db, buyer, approved)
        await pos.approve(db, self.p["purchase.head"], approved, "Within budget")

    # ── Main loop ────────────────────────────────────────────────────────────

    async def run(self, progress: Callable[[str], None] | None = None) -> None:
        """Replay the history day by day. Each step runs with the clock frozen at its
        simulated time, so approvals, releases, postings and alerts carry that time."""
        db = self.db

        def at(day: date, hour: int, minute: int = 0) -> Any:
            return clock.frozen_at(_at(day, hour, minute))

        with at(self.start, 7):
            await self.set_policies(self.start)
            await self.opening_balances(self.start)
        await db.commit()
        day = self.start
        while day <= self.end:
            monday = day.weekday() == 0
            week = self.week_index(day)
            if monday:
                with at(day, 8):
                    await self.transfers(day)
                with at(day, 8, 30):
                    await self.consumables(day)
                if day.day <= 7:
                    with at(day, 9):
                        await self.cycle_count(day)
                if week and week % 13 == 0:
                    with at(day, 9, 30):
                        await self.revise_prices(day)
                if week and week % 26 == 0:
                    with at(day, 9, 45):
                        await self.set_policies(day)
            with at(day, 12):
                await self.receipts(day)
            with at(day, 12, 30):
                await self.run_events(day)
            if monday:
                with at(day, 14):
                    await self.plan_production(day)
                with at(day, 14, 30):
                    await self.plan_purchases(day)
                if week == self.weeks - 1:  # a quotation round in the last full week
                    with at(day, 16):
                        await self.quotations(day)
            if day.weekday() == 2:
                with at(day, 15):
                    await self.run_production(day)
            if day.weekday() == 3:
                with at(day, 8):
                    await self.transfers(day)
            if day.weekday() == 4:
                with at(day, 17):
                    await self.sales(day)
            if day.weekday() == 6 or day == self.end:
                await db.commit()
                db.expunge_all()
                if progress and day.weekday() == 6 and week % 13 == 12:
                    progress(f"… simulated up to {day.isoformat()}")
            day += timedelta(days=1)
        with at(self.end, 10):
            await self.open_desk(self.end)
        # Bring calendar-based alerts up to today (real time).
        await evaluate_po_overdue(db, self.org_id, await org_today(db, self.org_id))
        await db.commit()


async def generate(
    *,
    seed: int = 42,
    weeks: int = 156,
    end_date: date | None = None,
    org_name: str = DEFAULT_ORG_NAME,
    email_domain: str = DEFAULT_EMAIL_DOMAIN,
    password: str,
    session_factory: async_sessionmaker[AsyncSession] = SessionLocal,
    progress: Callable[[str], None] | None = None,
) -> SeedResult:
    if not 4 <= weeks <= 260:
        raise ValueError("weeks must be between 4 and 260")
    today = datetime.now(TZ).date()
    end = end_date or today - timedelta(days=1)
    if end >= today:
        raise ValueError("end_date must be before today: the history covers complete days")
    async with session_factory() as db:
        existing = (
            await db.execute(select(User.id).where(User.email == f"admin@{email_domain}"))
        ).first()
        if existing:
            raise ValueError(
                f"A demo organisation for {email_domain} already exists; use another "
                "--email-domain or a fresh database."
            )
        gen = Generator(db, seed, weeks, end)
        # Master data (items, suppliers and their first prices, BOMs, lines) is dated to the
        # start of the history it takes part in.
        with clock.frozen_at(_at(gen.start, 6)):
            emails = await gen.setup(org_name, email_domain, password)
        await gen.run(progress)
        await gen.record_seed()
        fp, counts = await fingerprint(db, gen.org_id)
    return SeedResult(
        org_id=gen.org_id,
        org_name=org_name,
        admin_email=emails["admin"],
        user_emails=emails,
        start_date=gen.start,
        end_date=end,
        weeks=weeks,
        seed=seed,
        fingerprint=fp,
        counts=counts,
    )
