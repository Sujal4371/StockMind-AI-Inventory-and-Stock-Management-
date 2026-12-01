"""Master data for the synthetic textile demo (Phase 1 §6.6, DATA-01).

Everything here is invented for demonstration: the company, the suppliers (their names,
GSTINs, phone numbers and e-mail addresses on the reserved example.com domain), prices and
recipes. Prices are plausible orders of magnitude in INR for an Indian textile and garment
unit, not market quotes. Every record created from this file is stored with
data_source = 'synthetic' and the organisation is flagged as a demo.

The chain is: yarn → weaving (greige fabric, semi-finished) → dyeing + stitching (garments
and home textiles, finished goods), with dyes, chemicals, trims and packaging bought in.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date


@dataclass(frozen=True)
class ItemSpec:
    sku: str
    name: str
    item_type: str  # raw_material | packaging | consumable | semi_finished | finished_good
    uom: str
    cost: str  # standard cost, INR per base unit
    category: str


@dataclass(frozen=True)
class SupplierSpec:
    code: str
    name: str
    gstin: str
    city: str
    payment_terms_days: int
    lead_time_days: int
    # Delivery behaviour (synthetic): probability of being on time, mean days late when
    # late, probability of 1–2 days early, partial shipments, rejected quantities.
    on_time_p: float
    late_mean_days: float
    early_p: float
    partial_p: float
    reject_p: float
    # (sku, price INR per base unit, MOQ, order multiple, preferred)
    offers: tuple[tuple[str, str, str, str, bool], ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class ProductSpec:
    sku: str
    line: str
    base_weekly_demand: int  # finished goods: units per week before season and trend
    batch: int
    season: str  # "apparel" | "home" | "none"
    bom: tuple[tuple[str, str, str], ...]  # (component sku, qty per unit, scrap %)


ITEMS: tuple[ItemSpec, ...] = (
    # Yarn
    ItemSpec("YRN-CT20", "Cotton yarn 20s carded", "raw_material", "kg", "235", "Yarn / Cotton"),
    ItemSpec("YRN-CT30", "Cotton yarn 30s combed", "raw_material", "kg", "265", "Yarn / Cotton"),
    ItemSpec("YRN-CT40", "Cotton yarn 40s combed compact", "raw_material", "kg", "305", "Yarn / Cotton"),
    ItemSpec("YRN-PC45", "Poly-cotton yarn 45s (65/35)", "raw_material", "kg", "215", "Yarn / Blends"),
    ItemSpec("YRN-PV30", "Viscose yarn 30s", "raw_material", "kg", "240", "Yarn / Blends"),
    ItemSpec("YRN-PS150", "Polyester filament 150D", "raw_material", "kg", "145", "Yarn / Synthetic"),
    ItemSpec("YRN-EL40", "Elastane yarn 40D", "raw_material", "kg", "650", "Yarn / Synthetic"),
    ItemSpec("YRN-LN25", "Linen yarn 25 lea", "raw_material", "kg", "880", "Yarn / Linen"),
    # Dyes and chemicals
    ItemSpec("DYE-RRD", "Reactive red ME4BL", "raw_material", "kg", "520", "Dyes & chemicals / Dyes"),
    ItemSpec("DYE-RBL", "Reactive blue BRF", "raw_material", "kg", "560", "Dyes & chemicals / Dyes"),
    ItemSpec("DYE-RYL", "Reactive yellow 3RS", "raw_material", "kg", "480", "Dyes & chemicals / Dyes"),
    ItemSpec("DYE-RBK", "Reactive black B", "raw_material", "kg", "410", "Dyes & chemicals / Dyes"),
    ItemSpec("DYE-DNV", "Disperse navy", "raw_material", "kg", "690", "Dyes & chemicals / Dyes"),
    ItemSpec("CHM-SFT", "Silicone softener", "raw_material", "l", "180", "Dyes & chemicals / Auxiliaries"),
    ItemSpec("CHM-FIX", "Dye fixing agent", "raw_material", "kg", "210", "Dyes & chemicals / Auxiliaries"),
    ItemSpec("CHM-WET", "Wetting agent", "raw_material", "l", "150", "Dyes & chemicals / Auxiliaries"),
    ItemSpec("CHM-SDA", "Soda ash (light)", "raw_material", "kg", "32", "Dyes & chemicals / Basic"),
    ItemSpec("CHM-SLT", "Glauber salt", "raw_material", "kg", "12", "Dyes & chemicals / Basic"),
    ItemSpec("CHM-HYP", "Hydrogen peroxide 50%", "raw_material", "kg", "48", "Dyes & chemicals / Basic"),
    # Trims
    ItemSpec("TRM-BTN11", "Shirt buttons 11 mm", "raw_material", "pcs", "0.85", "Trims"),
    ItemSpec("TRM-ZIP18", "Trouser zip 18 cm", "raw_material", "pcs", "6.5", "Trims"),
    ItemSpec("TRM-THR40", "Sewing thread 40/2 (5000 m cone)", "raw_material", "cone", "68", "Trims"),
    ItemSpec("TRM-LBLW", "Woven brand label", "raw_material", "pcs", "1.2", "Trims"),
    ItemSpec("TRM-LBLC", "Printed care label", "raw_material", "pcs", "0.35", "Trims"),
    ItemSpec("TRM-ELS25", "Elastic tape 25 mm", "raw_material", "m", "7.5", "Trims"),
    ItemSpec("TRM-INT", "Fusible interlining", "raw_material", "m", "38", "Trims"),
    ItemSpec("TRM-DRW", "Cotton drawcord", "raw_material", "m", "4.2", "Trims"),
    # Packaging
    ItemSpec("PKG-PB", "Poly bag 12 x 16 in", "packaging", "pcs", "1.6", "Packaging"),
    ItemSpec("PKG-ZB", "Zip bag for bed linen", "packaging", "pcs", "9.5", "Packaging"),
    ItemSpec("PKG-CTN", "Corrugated carton 5-ply", "packaging", "pcs", "42", "Packaging"),
    ItemSpec("PKG-HTG", "Hang tag with string", "packaging", "pcs", "1.1", "Packaging"),
    ItemSpec("PKG-TAP", "BOPP carton tape", "packaging", "roll", "55", "Packaging"),
    ItemSpec("PKG-TSU", "Tissue paper sheet", "packaging", "pcs", "0.6", "Packaging"),
    # Consumables (issued to the shop floor, not on BOMs)
    ItemSpec("CON-NDL", "Sewing machine needles", "consumable", "pcs", "9", "Consumables"),
    ItemSpec("CON-OIL", "Machine oil", "consumable", "l", "210", "Consumables"),
    ItemSpec("CON-PCK", "Loom picker", "consumable", "pcs", "145", "Consumables"),
    ItemSpec("CON-BLT", "Loom drive belt", "consumable", "pcs", "620", "Consumables"),
    ItemSpec("CON-BOB", "Bobbins", "consumable", "pcs", "14", "Consumables"),
    # Greige fabric (woven in-house)
    ItemSpec("GRG-POP", "Cotton poplin greige 58 in", "semi_finished", "m", "72", "Fabric / Greige"),
    ItemSpec("GRG-OXF", "Cotton oxford greige 58 in", "semi_finished", "m", "84", "Fabric / Greige"),
    ItemSpec("GRG-TWL", "Cotton twill greige 58 in", "semi_finished", "m", "96", "Fabric / Greige"),
    ItemSpec("GRG-STR", "Stretch twill greige 58 in", "semi_finished", "m", "104", "Fabric / Greige"),
    ItemSpec("GRG-PCS", "Poly-cotton sheeting greige 90 in", "semi_finished", "m", "88", "Fabric / Greige"),
    ItemSpec("GRG-VSC", "Viscose rayon greige 44 in", "semi_finished", "m", "61", "Fabric / Greige"),
    ItemSpec("GRG-LIN", "Linen greige 58 in", "semi_finished", "m", "185", "Fabric / Greige"),
    # Finished goods
    ItemSpec("FG-SHP", "Men's poplin shirt", "finished_good", "pcs", "410", "Finished goods / Apparel"),
    ItemSpec("FG-SHO", "Men's oxford shirt", "finished_good", "pcs", "455", "Finished goods / Apparel"),
    ItemSpec("FG-SHL", "Men's linen shirt", "finished_good", "pcs", "720", "Finished goods / Apparel"),
    ItemSpec("FG-TRC", "Cotton chino trousers", "finished_good", "pcs", "520", "Finished goods / Apparel"),
    ItemSpec("FG-TRS", "Stretch trousers", "finished_good", "pcs", "560", "Finished goods / Apparel"),
    ItemSpec("FG-KRV", "Women's viscose kurta", "finished_good", "pcs", "390", "Finished goods / Apparel"),
    ItemSpec("FG-KRC", "Women's cotton kurta", "finished_good", "pcs", "430", "Finished goods / Apparel"),
    ItemSpec("FG-PYJ", "Cotton pyjama", "finished_good", "pcs", "280", "Finished goods / Apparel"),
    ItemSpec("FG-BSD", "Double bedsheet set", "finished_good", "pcs", "690", "Finished goods / Home"),
    ItemSpec("FG-BSS", "Single bedsheet set", "finished_good", "pcs", "470", "Finished goods / Home"),
    ItemSpec("FG-PLW", "Pillow cover pair", "finished_good", "pcs", "160", "Finished goods / Home"),
    ItemSpec("FG-CRT", "Curtain panel 7 ft", "finished_good", "pcs", "540", "Finished goods / Home"),
    ItemSpec("FG-APR", "Kitchen apron", "finished_good", "pcs", "190", "Finished goods / Home"),
    ItemSpec("FG-NPK", "Linen napkin set of 6", "finished_good", "pcs", "610", "Finished goods / Home"),
)  # fmt: skip


SUPPLIERS: tuple[SupplierSpec, ...] = (
    SupplierSpec(
        "IND-SPIN", "Indravati Spinning Mills (synthetic)", "33AABCI1234F1Z5", "Coimbatore",
        45, 10, on_time_p=0.82, late_mean_days=3.0, early_p=0.10, partial_p=0.12, reject_p=0.05,
        offers=(
            ("YRN-CT20", "235", "500", "50", True),
            ("YRN-CT30", "265", "500", "50", True),
            ("YRN-CT40", "305", "500", "50", True),
            ("YRN-PC45", "222", "500", "50", False),
        ),
    ),
    SupplierSpec(
        "GOD-FIB", "Godavari Fibres and Yarns (synthetic)", "36AACCG5678K1Z2", "Hyderabad",
        30, 14, on_time_p=0.62, late_mean_days=5.5, early_p=0.05, partial_p=0.20, reject_p=0.08,
        offers=(
            ("YRN-PC45", "215", "400", "50", True),
            ("YRN-PV30", "240", "400", "50", True),
            ("YRN-PS150", "145", "300", "50", True),
            ("YRN-EL40", "650", "25", "5", True),
            ("YRN-LN25", "880", "100", "25", True),
            ("YRN-CT30", "272", "500", "50", False),
            ("YRN-CT40", "312", "500", "50", False),
        ),
    ),
    SupplierSpec(
        "RANG-DYE", "Rangsutra Dyechem (synthetic)", "24AAFCR9012L1Z8", "Ahmedabad",
        30, 7, on_time_p=0.88, late_mean_days=2.0, early_p=0.15, partial_p=0.05, reject_p=0.03,
        offers=(
            ("DYE-RRD", "520", "25", "25", True),
            ("DYE-RBL", "560", "25", "25", True),
            ("DYE-RYL", "480", "25", "25", True),
            ("DYE-RBK", "410", "25", "25", True),
            ("DYE-DNV", "690", "25", "25", True),
            ("CHM-FIX", "225", "50", "25", False),
        ),
    ),
    SupplierSpec(
        "SAB-CHEM", "Sabarmati Process Chemicals (synthetic)", "24AAGCS3456M1Z1", "Vadodara",
        21, 6, on_time_p=0.55, late_mean_days=4.0, early_p=0.05, partial_p=0.15, reject_p=0.04,
        offers=(
            ("CHM-SFT", "180", "200", "50", True),
            ("CHM-FIX", "210", "50", "25", True),
            ("CHM-WET", "150", "100", "50", True),
            ("CHM-SDA", "32", "1000", "50", True),
            ("CHM-SLT", "12", "2000", "50", True),
            ("CHM-HYP", "48", "500", "35", True),
            ("DYE-RBK", "428", "50", "25", False),
        ),
    ),
    SupplierSpec(
        "KALP-TRM", "Kalptaru Trims (synthetic)", "27AAKFK7890N1Z4", "Mumbai",
        30, 8, on_time_p=0.74, late_mean_days=3.5, early_p=0.08, partial_p=0.30, reject_p=0.06,
        offers=(
            ("TRM-BTN11", "0.85", "10000", "1000", True),
            ("TRM-ZIP18", "6.5", "2000", "500", True),
            ("TRM-THR40", "68", "100", "20", True),
            ("TRM-LBLW", "1.2", "5000", "1000", True),
            ("TRM-LBLC", "0.35", "10000", "1000", True),
            ("TRM-ELS25", "7.5", "1000", "100", True),
            ("TRM-INT", "38", "500", "50", True),
            ("TRM-DRW", "4.2", "1000", "100", True),
            ("CON-NDL", "9", "500", "100", True),
            ("CON-BOB", "14", "200", "50", True),
        ),
    ),
    SupplierSpec(
        "SAHY-PKG", "Sahyog Pack and Shopfloor Supplies (synthetic)", "27AADFS2468P1Z7", "Pune",
        15, 5, on_time_p=0.90, late_mean_days=1.5, early_p=0.20, partial_p=0.06, reject_p=0.02,
        offers=(
            ("PKG-PB", "1.6", "5000", "500", True),
            ("PKG-ZB", "9.5", "1000", "100", True),
            ("PKG-CTN", "42", "300", "50", True),
            ("PKG-HTG", "1.1", "5000", "500", True),
            ("PKG-TAP", "55", "48", "12", True),
            ("PKG-TSU", "0.6", "5000", "1000", True),
            ("CON-OIL", "210", "40", "20", True),
            ("CON-PCK", "145", "20", "10", True),
            ("CON-BLT", "620", "4", "2", True),
        ),
    ),
)  # fmt: skip


def _dyeing(fabric_m: float, dye: str, dye_kg_per_m: float = 0.008) -> list[tuple[str, str, str]]:
    """Dyes and auxiliaries for dyeing `fabric_m` metres of fabric."""

    def r(x: float) -> str:
        return f"{x:.4f}"

    return [
        (dye, r(fabric_m * dye_kg_per_m), "2"),
        ("CHM-SFT", r(fabric_m * 0.006), "0"),
        ("CHM-FIX", r(fabric_m * 0.003), "0"),
        ("CHM-WET", r(fabric_m * 0.002), "0"),
        ("CHM-SDA", r(fabric_m * 0.015), "0"),
        ("CHM-SLT", r(fabric_m * 0.05), "0"),
        ("CHM-HYP", r(fabric_m * 0.004), "0"),
    ]


_GARMENT_PACK = [
    ("TRM-THR40", "0.0500", "0"),
    ("TRM-LBLW", "1", "0"),
    ("TRM-LBLC", "1", "0"),
    ("PKG-PB", "1", "0"),
    ("PKG-HTG", "1", "0"),
    ("PKG-CTN", "0.0420", "0"),
    ("PKG-TAP", "0.0040", "0"),
]
_HOME_PACK = [
    ("TRM-THR40", "0.0300", "0"),
    ("TRM-LBLC", "1", "0"),
    ("PKG-TSU", "1", "0"),
    ("PKG-CTN", "0.0500", "0"),
    ("PKG-TAP", "0.0040", "0"),
]


def _garment(fabric: str, metres: float, dye: str, extra: list[tuple[str, str, str]]) -> tuple:
    return tuple([(fabric, f"{metres:.4f}", "4"), *_dyeing(metres, dye), *_GARMENT_PACK, *extra])


def _home(fabric: str, metres: float, dye: str, extra: list[tuple[str, str, str]]) -> tuple:
    return tuple(
        [(fabric, f"{metres:.4f}", "3"), *_dyeing(metres, dye, 0.007), *_HOME_PACK, *extra]
    )


PRODUCTS: tuple[ProductSpec, ...] = (
    # Weaving: greige fabric from yarn (kg of yarn per metre, with weaving waste)
    ProductSpec("GRG-POP", "L-WEAVE", 0, 500, "none", (("YRN-CT40", "0.1600", "3"),)),
    ProductSpec("GRG-OXF", "L-WEAVE", 0, 500, "none", (("YRN-CT30", "0.2000", "3"),)),
    ProductSpec("GRG-TWL", "L-WEAVE", 0, 500, "none", (("YRN-CT20", "0.3000", "3"),)),
    ProductSpec("GRG-STR", "L-WEAVE", 0, 500, "none",
                (("YRN-CT20", "0.2700", "3"), ("YRN-EL40", "0.0120", "5"))),
    ProductSpec("GRG-PCS", "L-WEAVE", 0, 500, "none", (("YRN-PC45", "0.2500", "3"),)),
    ProductSpec("GRG-VSC", "L-WEAVE", 0, 500, "none", (("YRN-PV30", "0.1400", "4"),)),
    ProductSpec("GRG-LIN", "L-WEAVE", 0, 250, "none", (("YRN-LN25", "0.1800", "5"),)),
    # Garments
    ProductSpec("FG-SHP", "L-STITCH", 520, 100, "apparel",
                _garment("GRG-POP", 1.6, "DYE-RBL", [("TRM-BTN11", "11", "2"), ("TRM-INT", "0.2000", "3")])),
    ProductSpec("FG-SHO", "L-STITCH", 360, 100, "apparel",
                _garment("GRG-OXF", 1.65, "DYE-RYL", [("TRM-BTN11", "12", "2"), ("TRM-INT", "0.2000", "3")])),
    ProductSpec("FG-SHL", "L-STITCH", 140, 50, "apparel",
                _garment("GRG-LIN", 1.6, "DYE-RYL", [("TRM-BTN11", "11", "2")])),
    ProductSpec("FG-TRC", "L-STITCH", 300, 100, "apparel",
                _garment("GRG-TWL", 1.3, "DYE-RBK", [("TRM-ZIP18", "1", "1"), ("TRM-BTN11", "2", "2")])),
    ProductSpec("FG-TRS", "L-STITCH", 220, 100, "apparel",
                _garment("GRG-STR", 1.3, "DYE-RBK", [("TRM-ZIP18", "1", "1"), ("TRM-BTN11", "2", "2")])),
    ProductSpec("FG-KRV", "L-STITCH", 380, 100, "apparel", _garment("GRG-VSC", 2.5, "DYE-RRD", [])),
    ProductSpec("FG-KRC", "L-STITCH", 260, 100, "apparel", _garment("GRG-POP", 2.4, "DYE-RRD", [])),
    ProductSpec("FG-PYJ", "L-STITCH", 240, 100, "apparel",
                _garment("GRG-POP", 2.0, "DYE-RBL", [("TRM-ELS25", "0.9000", "2"), ("TRM-DRW", "1.2000", "2")])),
    # Home textiles
    ProductSpec("FG-BSD", "L-HOME", 260, 50, "home",
                _home("GRG-PCS", 5.2, "DYE-DNV", [("PKG-ZB", "1", "0")])),
    ProductSpec("FG-BSS", "L-HOME", 180, 50, "home",
                _home("GRG-PCS", 3.4, "DYE-DNV", [("PKG-ZB", "1", "0")])),
    ProductSpec("FG-PLW", "L-HOME", 320, 100, "home", _home("GRG-PCS", 1.0, "DYE-RBL", [])),
    ProductSpec("FG-CRT", "L-HOME", 120, 50, "home", _home("GRG-TWL", 3.0, "DYE-RRD", [])),
    ProductSpec("FG-APR", "L-HOME", 200, 100, "home", _home("GRG-TWL", 0.9, "DYE-RBK", [])),
    ProductSpec("FG-NPK", "L-HOME", 90, 50, "home", _home("GRG-LIN", 1.2, "DYE-RYL", [])),
)  # fmt: skip


# (code, name, capacity per day in the line's output unit, working ISO weekdays)
LINES: tuple[tuple[str, str, str, tuple[int, ...]], ...] = (
    ("L-WEAVE", "Weaving shed (air-jet looms)", "2600", (1, 2, 3, 4, 5, 6)),
    ("L-STITCH", "Garment stitching and finishing", "600", (1, 2, 3, 4, 5, 6)),
    ("L-HOME", "Home textiles cut-and-sew", "320", (1, 2, 3, 4, 5, 6)),
)

WAREHOUSES: tuple[tuple[str, str, str], ...] = (
    ("PLANT", "Plant stores (Bhiwandi)", "Synthetic address: Plot 14, Textile Park, Bhiwandi"),
    ("DISPATCH", "Finished-goods dispatch (Bhiwandi)", "Synthetic address: Gala 3, Bhiwandi"),
)

# Weekly shop-floor use of consumables (base units), issued every Monday.
CONSUMABLE_USE: dict[str, float] = {
    "CON-NDL": 120, "CON-OIL": 9, "CON-PCK": 4, "CON-BLT": 0.6, "CON-BOB": 40,
}  # fmt: skip

# Month multipliers (Jan … Dec): festive peak around Navratri/Diwali, monsoon dip.
SEASON: dict[str, tuple[float, ...]] = {
    "apparel": (1.0, 0.95, 1.05, 1.1, 1.1, 0.9, 0.8, 0.85, 1.1, 1.35, 1.3, 1.05),
    "home": (1.0, 0.95, 0.95, 1.0, 1.05, 0.9, 0.85, 0.9, 1.1, 1.4, 1.35, 1.1),
    "none": (1.0,) * 12,
}
ANNUAL_GROWTH = 0.06

# Factory-wide holidays (a synthetic calendar based on public holidays).
HOLIDAYS: tuple[tuple[date, str], ...] = (
    (date(2023, 1, 26), "Republic Day"), (date(2023, 3, 8), "Holi"),
    (date(2023, 8, 15), "Independence Day"), (date(2023, 10, 2), "Gandhi Jayanti"),
    (date(2023, 11, 13), "Diwali"),
    (date(2024, 1, 26), "Republic Day"), (date(2024, 3, 25), "Holi"),
    (date(2024, 8, 15), "Independence Day"), (date(2024, 10, 2), "Gandhi Jayanti"),
    (date(2024, 11, 1), "Diwali"),
    (date(2025, 1, 26), "Republic Day"), (date(2025, 3, 14), "Holi"),
    (date(2025, 8, 15), "Independence Day"), (date(2025, 10, 2), "Gandhi Jayanti"),
    (date(2025, 10, 21), "Diwali"),
    (date(2026, 1, 26), "Republic Day"), (date(2026, 3, 4), "Holi"),
    (date(2026, 8, 15), "Independence Day"), (date(2026, 10, 2), "Gandhi Jayanti"),
    (date(2026, 11, 9), "Diwali"),
    (date(2027, 1, 26), "Republic Day"),
)  # fmt: skip

REJECTION_REASONS = (
    "Shade variation against approved lab dip",
    "Count below specification",
    "Wet or damaged cartons",
    "Torn packaging",
    "Short length on rolls",
)

# Demo users: (role, name, e-mail local part)
USERS: tuple[tuple[str, str, str], ...] = (
    ("admin", "Asha Kulkarni", "admin"),
    ("inventory_manager", "Vikram Patil", "stores"),
    ("procurement_manager", "Rahul Mehta", "buyer"),
    ("procurement_manager", "Meera Iyer", "purchase.head"),
    ("production_manager", "Sanjay Rao", "production"),
    ("business_owner", "Kavita Shah", "owner"),
)
