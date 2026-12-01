"""Integration tests for Demand Forecasting (Phase 4, Module C): FCST-07, APIs, lifecycle, RLS."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from httpx import AsyncClient

import app.forecasting.jobs  # noqa: F401
from app.platform.jobs import run_once
from tests.conftest import Session, create_user, register
from tests.factories import (
    API,
    make_item,
    make_warehouse,
    post_move,
    stock_in,
)


@pytest.fixture
async def forecaster(client: AsyncClient, admin: Session) -> Session:
    """A user holding inventory_manager role (has forecast.read and forecast.train)."""
    return await create_user(client, admin, "inventory_manager")


@pytest.fixture
async def viewer(client: AsyncClient, admin: Session) -> Session:
    """A user holding business_owner role (has forecast.read, but not forecast.train)."""
    return await create_user(client, admin, "business_owner")


async def test_fcst_07_versioning_lifecycle_and_activation(
    client: AsyncClient, admin: Session, forecaster: Session, viewer: Session
) -> None:
    """FCST-07: Forecast run stores model, parameters, window, metrics, and code version.
    Activating a model changes what GET /forecasts/items/{id} returns.
    """
    wh = await make_warehouse(client, admin, "FCST-WH-01")
    item = await make_item(client, admin, sku="FCST-ITEM-01", standard_cost="120.00")
    item_id = item["id"]

    # 1. Seed initial stock and 16 weeks of ledger sales outflows
    await stock_in(client, admin, item_id, wh["id"], "50000")

    base_date = datetime.now(UTC) - timedelta(weeks=16)
    for w in range(16):
        outflow_time = base_date + timedelta(weeks=w, days=1)
        await post_move(
            client,
            admin,
            "issue",
            item_id,
            wh["id"],
            str(100 + (w % 4) * 20),
            occurred_at=outflow_time.isoformat(),
            reference={"type": "sales"},
            notes=f"Weekly sales week {w}",
        )

    # 2. Rebuild demand history from ledger
    reb_res = await client.post(
        f"{API}/forecasts/rebuild-history",
        headers=forecaster.headers,
        json=[item_id],
    )
    assert reb_res.status_code == 200
    reb_data = reb_res.json()
    assert reb_data["items_processed"] >= 1
    assert reb_data["weeks_created"] >= 16

    # 3. GET /forecasts/history: verify weekly points and censorship
    hist_res = await client.get(
        f"{API}/forecasts/history?item_id={item_id}",
        headers=viewer.headers,
    )
    assert hist_res.status_code == 200
    hist_data = hist_res.json()
    assert hist_data["item_id"] == item_id
    assert len(hist_data["points"]) >= 16
    for pt in hist_data["points"]:
        assert Decimal(pt["quantity"]) >= Decimal("100")
        assert "censored" in pt
        assert pt["source"] == "ledger"

    # 4. POST /forecasts/runs (sync=true): train models
    run_res = await client.post(
        f"{API}/forecasts/runs?sync=true",
        headers=forecaster.headers,
        json={"item_ids": [item_id], "horizon_weeks": 12, "rebuild_history": False},
    )
    assert run_res.status_code == 202
    run_info = run_res.json()
    assert run_info["status"] == "completed"
    run_id = run_info["run_id"]

    # 5. GET /forecasts/runs/{run_id}: check leaderboard and metadata
    detail_res = await client.get(
        f"{API}/forecasts/runs/{run_id}",
        headers=viewer.headers,
    )
    assert detail_res.status_code == 200
    detail_data = detail_res.json()
    run_meta = detail_data["run"]
    assert run_meta["code_version"] == "0.4.0"
    assert run_meta["horizon_weeks"] == 12
    assert run_meta["status"] == "completed"

    models = detail_data["models"]
    assert len(models) >= 4  # naive, ma4, ma8, ses
    model_types = {m["model_type"] for m in models}
    assert {"naive", "moving_average_4", "moving_average_8", "ses"} <= model_types

    # Verify model evaluation fields
    for m in models:
        assert m["n_points"] >= 16
        assert m["train_start"] is not None
        assert m["train_end"] is not None
        assert "wape" in m["metrics"]
        assert "rmse" in m["metrics"]
        assert "mase" in m["metrics"]
        assert "bias" in m["metrics"]

    # Check that exactly one model was selected for the item
    selected_models = [m for m in models if m["selected"]]
    assert len(selected_models) == 1
    selected_m = selected_models[0]
    assert selected_m["is_active"] is True
    assert selected_m["selection_reason"] is not None

    # 6. GET /forecasts/items/{item_id}: returns currently active forecast
    act_res = await client.get(
        f"{API}/forecasts/items/{item_id}",
        headers=viewer.headers,
    )
    assert act_res.status_code == 200
    act_data = act_res.json()
    assert act_data["is_active"] is True
    assert act_data["model_id"] == selected_m["id"]
    assert act_data["model_type"] == selected_m["model_type"]
    assert len(act_data["values"]) == 12

    for v in act_data["values"]:
        p10 = Decimal(v["p10"])
        pt = Decimal(v["point"])
        p90 = Decimal(v["p90"])
        assert Decimal("0") <= p10 <= pt <= p90

    # 7. Model activation (pinning):
    # Pick a different evaluated model from the run and activate it
    other_model = [m for m in models if m["id"] != selected_m["id"]][0]
    act_post_res = await client.post(
        f"{API}/forecasts/items/{item_id}/activate",
        headers=forecaster.headers,
        json={"model_id": other_model["id"]},
    )
    assert act_post_res.status_code == 200
    new_active = act_post_res.json()
    assert new_active["model_id"] == other_model["id"]
    assert new_active["model_type"] == other_model["model_type"]

    # Verify subsequent GET returns the newly pinned model
    verify_res = await client.get(
        f"{API}/forecasts/items/{item_id}",
        headers=viewer.headers,
    )
    assert verify_res.status_code == 200
    assert verify_res.json()["model_id"] == other_model["id"]


async def test_forecast_background_worker_execution(
    client: AsyncClient, admin: Session, forecaster: Session
) -> None:
    """FR-FCST-10: Asynchronous background training job execution."""
    item = await make_item(client, admin, sku="FCST-ASYNC-01")

    # Enqueue background job (sync=false)
    post_res = await client.post(
        f"{API}/forecasts/runs",
        headers=forecaster.headers,
        json={"item_ids": [item["id"]], "horizon_weeks": 8},
    )
    assert post_res.status_code == 202
    resp = post_res.json()
    assert resp["status"] == "queued"
    job_id = resp["job_id"]

    # Worker executes the background job
    processed = await run_once(worker_id="test-forecasting-worker")
    assert processed == uuid.UUID(job_id)

    # Job status endpoint reports completed
    job_res = await client.get(f"{API}/jobs/{job_id}", headers=forecaster.headers)
    assert job_res.status_code == 200
    job_data = job_res.json()
    assert job_data["status"] == "succeeded"
    assert "run_id" in job_data["result"]


async def test_forecast_tenant_isolation(
    client: AsyncClient, admin: Session, forecaster: Session
) -> None:
    """SEC-02: Tenant isolation on forecast runs, items, and models."""
    item = await make_item(client, admin, sku="FCST-TENANT-A")
    run_res = await client.post(
        f"{API}/forecasts/runs?sync=true",
        headers=forecaster.headers,
        json={"item_ids": [item["id"]], "horizon_weeks": 4},
    )
    assert run_res.status_code == 202
    run_id = run_res.json()["run_id"]

    # Register tenant B
    org_b = await register(client, org_name="Org B Textiles")
    headers_b = org_b.headers

    # Org B admin cannot access Org A's forecast run
    detail_res = await client.get(f"{API}/forecasts/runs/{run_id}", headers=headers_b)
    assert detail_res.status_code == 404

    # Org B admin cannot access Org A's item forecast
    item_res = await client.get(f"{API}/forecasts/items/{item['id']}", headers=headers_b)
    assert item_res.status_code == 404

    # Org B admin cannot activate Org A's item model
    act_res = await client.post(
        f"{API}/forecasts/items/{item['id']}/activate",
        headers=headers_b,
        json={"model_id": str(uuid.uuid4())},
    )
    assert act_res.status_code == 404
