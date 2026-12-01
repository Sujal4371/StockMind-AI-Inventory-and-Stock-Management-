"""Role → permission matrix (Phase 1 §2.3). Code checks permissions, never role names."""

from __future__ import annotations

import enum


class UserRole(enum.StrEnum):
    ADMIN = "admin"
    INVENTORY_MANAGER = "inventory_manager"
    PROCUREMENT_MANAGER = "procurement_manager"
    PRODUCTION_MANAGER = "production_manager"
    BUSINESS_OWNER = "business_owner"


class Permission(enum.StrEnum):
    # Platform
    ORG_SETTINGS_MANAGE = "org.settings.manage"
    USERS_MANAGE = "users.manage"
    AUDIT_READ = "audit.read"
    # Read access
    ITEMS_READ = "items.read"
    STOCK_READ = "stock.read"
    SUPPLIERS_READ = "suppliers.read"
    PO_READ = "po.read"
    PRODUCTION_READ = "production.read"
    FORECAST_READ = "forecast.read"
    SIM_READ = "sim.read"
    ANALYTICS_READ = "analytics.read"
    # Inventory
    ITEMS_WRITE = "items.write"
    WAREHOUSES_WRITE = "warehouses.write"
    STOCK_POST = "stock.post"  # issue, transfer, production consumption/output
    STOCK_POST_PRODUCTION = "stock.post.production"  # production consumption/output only
    STOCK_ADJUST = "stock.adjust"
    GRN_POST = "grn.post"
    # Procurement
    SUPPLIERS_WRITE = "suppliers.write"
    QUOTATIONS_WRITE = "quotations.write"
    REQUISITION_CREATE = "requisition.create"
    REQUISITION_APPROVE = "requisition.approve"
    PO_CREATE = "po.create"
    PO_SUBMIT = "po.submit"
    PO_ORDER = "po.order"
    PO_CANCEL = "po.cancel"
    PO_APPROVE = "po.approve"
    PO_APPROVE_HIGH_VALUE = "po.approve.high_value"
    # Production, forecasting, simulation, optimization
    PRODUCTION_WRITE = "production.write"
    FORECAST_TRAIN = "forecast.train"
    SIM_RUN = "sim.run"
    SIM_SAVE = "sim.save"
    OPT_RUN = "opt.run"
    # Analytics and AI
    ANALYTICS_FINANCE = "analytics.finance"
    COPILOT_USE = "copilot.use"
    DOCS_READ = "docs.read"
    DOCS_WRITE = "docs.write"


P = Permission

_READ_ALL = {
    P.ITEMS_READ,
    P.STOCK_READ,
    P.SUPPLIERS_READ,
    P.PO_READ,
    P.PRODUCTION_READ,
    P.FORECAST_READ,
    P.SIM_READ,
    P.ANALYTICS_READ,
    P.SIM_RUN,
    P.SIM_SAVE,
    P.COPILOT_USE,
    P.DOCS_READ,
}

ROLE_PERMISSIONS: dict[UserRole, frozenset[Permission]] = {
    UserRole.ADMIN: frozenset(Permission),
    UserRole.INVENTORY_MANAGER: frozenset(
        _READ_ALL
        | {
            P.ITEMS_WRITE,
            P.WAREHOUSES_WRITE,
            P.STOCK_POST,
            P.STOCK_POST_PRODUCTION,
            P.STOCK_ADJUST,
            P.GRN_POST,
            P.REQUISITION_CREATE,
            P.FORECAST_TRAIN,
        }
    ),
    UserRole.PROCUREMENT_MANAGER: frozenset(
        _READ_ALL
        | {
            P.SUPPLIERS_WRITE,
            P.QUOTATIONS_WRITE,
            P.REQUISITION_CREATE,
            P.REQUISITION_APPROVE,
            P.PO_CREATE,
            P.PO_SUBMIT,
            P.PO_ORDER,
            P.PO_CANCEL,
            P.PO_APPROVE,
            P.FORECAST_TRAIN,
            P.OPT_RUN,
            P.ANALYTICS_FINANCE,
            P.DOCS_WRITE,
        }
    ),
    UserRole.PRODUCTION_MANAGER: frozenset(
        _READ_ALL | {P.STOCK_POST_PRODUCTION, P.REQUISITION_CREATE, P.PRODUCTION_WRITE, P.OPT_RUN}
    ),
    UserRole.BUSINESS_OWNER: frozenset(
        _READ_ALL
        | {P.AUDIT_READ, P.PO_APPROVE, P.PO_APPROVE_HIGH_VALUE, P.OPT_RUN, P.ANALYTICS_FINANCE}
    ),
}


def permissions_for(role: UserRole | str) -> frozenset[Permission]:
    return ROLE_PERMISSIONS[UserRole(role)]
