"""Phase 4: demand forecasting tables and forced row-level security.

Tables added:
- demand_history
- forecast_runs
- forecast_models
- forecast_values

All tables are tenant-isolated via forced RLS using app_current_org(), with grants to APP_DB_ROLE.

Revision ID: 0003
Revises: 0002
Create Date: 2026-10-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.config import settings

# revision identifiers, used by Alembic.
revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FORECASTING_TABLES = (
    "demand_history",
    "forecast_runs",
    "forecast_models",
    "forecast_values",
)


def upgrade() -> None:
    # 1. demand_history
    op.create_table(
        "demand_history",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("item_id", sa.UUID(), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_type", sa.String(length=16), server_default="week", nullable=False),
        sa.Column("quantity", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("source", sa.String(length=32), server_default="ledger", nullable=False),
        sa.Column("censored", sa.Boolean(), server_default="false", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["item_id"],
            ["items.id"],
            name=op.f("fk_demand_history_item_id_items"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_demand_history_org_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_demand_history")),
        sa.UniqueConstraint(
            "org_id",
            "item_id",
            "period_type",
            "period_start",
            name="uq_demand_history_period",
        ),
    )
    op.create_index(
        "ix_demand_history_org_item_period",
        "demand_history",
        ["org_id", "item_id", "period_start"],
        unique=False,
    )

    # 2. forecast_runs
    op.create_table(
        "forecast_runs",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("status", sa.String(length=32), server_default="pending", nullable=False),
        sa.Column("triggered_by", sa.UUID(), nullable=True),
        sa.Column("horizon_weeks", sa.Integer(), server_default="12", nullable=False),
        sa.Column("code_version", sa.String(length=32), server_default="0.4.0", nullable=False),
        sa.Column("job_id", sa.UUID(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["jobs.id"],
            name=op.f("fk_forecast_runs_job_id_jobs"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_forecast_runs_org_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["triggered_by"],
            ["users.id"],
            name=op.f("fk_forecast_runs_triggered_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_forecast_runs")),
    )
    op.create_index(
        "ix_forecast_runs_org_created",
        "forecast_runs",
        ["org_id", "created_at"],
        unique=False,
    )

    # 3. forecast_models
    op.create_table(
        "forecast_models",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("run_id", sa.UUID(), nullable=False),
        sa.Column("item_id", sa.UUID(), nullable=False),
        sa.Column("model_type", sa.String(length=32), nullable=False),
        sa.Column(
            "params", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False
        ),
        sa.Column(
            "features", postgresql.JSONB(astext_type=sa.Text()), server_default="[]", nullable=False
        ),
        sa.Column("train_start", sa.Date(), nullable=False),
        sa.Column("train_end", sa.Date(), nullable=False),
        sa.Column("n_points", sa.Integer(), nullable=False),
        sa.Column(
            "metrics", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False
        ),
        sa.Column("baseline_wape", sa.Numeric(precision=18, scale=6), nullable=True),
        sa.Column("confidence_tier", sa.String(length=16), nullable=False),
        sa.Column("selected", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("selection_reason", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), server_default="false", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["item_id"],
            ["items.id"],
            name=op.f("fk_forecast_models_item_id_items"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_forecast_models_org_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["forecast_runs.id"],
            name=op.f("fk_forecast_models_run_id_forecast_runs"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_forecast_models")),
    )
    op.create_index(
        "ix_forecast_models_org_run_item",
        "forecast_models",
        ["org_id", "run_id", "item_id"],
        unique=False,
    )
    op.create_index(
        "ix_forecast_models_org_item_active",
        "forecast_models",
        ["org_id", "item_id", "is_active"],
        unique=False,
    )
    op.create_index(
        "uq_forecast_models_active",
        "forecast_models",
        ["org_id", "item_id"],
        unique=True,
        postgresql_where=sa.text("is_active IS TRUE"),
    )

    # 4. forecast_values
    op.create_table(
        "forecast_values",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("forecast_model_id", sa.UUID(), nullable=False),
        sa.Column("item_id", sa.UUID(), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("horizon_step", sa.Integer(), nullable=False),
        sa.Column("point", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("p10", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("p90", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["forecast_model_id"],
            ["forecast_models.id"],
            name=op.f("fk_forecast_values_forecast_model_id_forecast_models"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["item_id"],
            ["items.id"],
            name=op.f("fk_forecast_values_item_id_items"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_forecast_values_org_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_forecast_values")),
        sa.UniqueConstraint(
            "forecast_model_id",
            "period_start",
            name="uq_forecast_values_model_period",
        ),
    )
    op.create_index(
        "ix_forecast_values_org_item_period",
        "forecast_values",
        ["org_id", "item_id", "period_start"],
        unique=False,
    )

    # Row-Level Security
    for table in FORECASTING_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} "
            "USING (org_id = app_current_org()) WITH CHECK (org_id = app_current_org())"
        )

    # Role Grants
    role = settings.APP_DB_ROLE
    for table in FORECASTING_TABLES:
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO {role}")


def downgrade() -> None:
    role = settings.APP_DB_ROLE
    op.execute(
        f"""
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}') THEN
            REVOKE ALL ON {", ".join(FORECASTING_TABLES)} FROM {role};
          END IF;
        END $$
        """
    )
    op.drop_table("forecast_values")
    op.drop_table("forecast_models")
    op.drop_table("forecast_runs")
    op.drop_table("demand_history")
