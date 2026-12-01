"""Phase 5: digital twin simulation tables and forced row-level security.

Tables added:
- simulation_snapshots
- simulation_scenarios
- simulation_runs

All tables are tenant-isolated via forced RLS using app_current_org(), with grants to APP_DB_ROLE.

Revision ID: 0004
Revises: 0003
Create Date: 2026-10-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.config import settings

# revision identifiers, used by Alembic.
revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SIMULATION_TABLES = (
    "simulation_snapshots",
    "simulation_scenarios",
    "simulation_runs",
)


def upgrade() -> None:
    # 1. simulation_snapshots
    op.create_table(
        "simulation_snapshots",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("as_of", sa.DateTime(timezone=True), nullable=False),
        sa.Column("content_hash", sa.String(length=71), nullable=False),
        sa.Column("item_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("order_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("snapshot_data", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_simulation_snapshots_org_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_simulation_snapshots")),
    )
    op.create_index(
        "ix_simulation_snapshots_org_hash",
        "simulation_snapshots",
        ["org_id", "content_hash"],
        unique=False,
    )
    op.create_index(
        op.f("ix_simulation_snapshots_org_id"),
        "simulation_snapshots",
        ["org_id"],
        unique=False,
    )

    # 2. simulation_scenarios
    op.create_table(
        "simulation_scenarios",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("horizon_days", sa.Integer(), nullable=False, server_default="30"),
        sa.Column(
            "options", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="{}"
        ),
        sa.Column(
            "modifications",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default="[]",
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_simulation_scenarios_org_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_simulation_scenarios")),
    )
    op.create_index(
        "ix_simulation_scenarios_org_name",
        "simulation_scenarios",
        ["org_id", "name"],
        unique=False,
    )
    op.create_index(
        op.f("ix_simulation_scenarios_org_id"),
        "simulation_scenarios",
        ["org_id"],
        unique=False,
    )

    # 3. simulation_runs
    op.create_table(
        "simulation_runs",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("snapshot_id", sa.UUID(), nullable=False),
        sa.Column("scenario_id", sa.UUID(), nullable=True),
        sa.Column("name", sa.String(length=200), nullable=False, server_default="Simulation Run"),
        sa.Column("status", sa.String(length=30), nullable=False, server_default="succeeded"),
        sa.Column("mode", sa.String(length=30), nullable=False, server_default="deterministic"),
        sa.Column(
            "engine_version", sa.String(length=30), nullable=False, server_default="twin-1.0.0"
        ),
        sa.Column("input_hash", sa.String(length=71), nullable=False),
        sa.Column("result_hash", sa.String(length=71), nullable=False),
        sa.Column(
            "summary", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="{}"
        ),
        sa.Column(
            "result_data",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default="{}",
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "completed_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_simulation_runs_org_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["snapshot_id"],
            ["simulation_snapshots.id"],
            name=op.f("fk_simulation_runs_snapshot_id_simulation_snapshots"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["scenario_id"],
            ["simulation_scenarios.id"],
            name=op.f("fk_simulation_runs_scenario_id_simulation_scenarios"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_simulation_runs")),
    )
    op.create_index(
        "ix_simulation_runs_org_snapshot",
        "simulation_runs",
        ["org_id", "snapshot_id"],
        unique=False,
    )
    op.create_index(
        "ix_simulation_runs_org_created",
        "simulation_runs",
        ["org_id", "created_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_simulation_runs_org_id"),
        "simulation_runs",
        ["org_id"],
        unique=False,
    )

    # Row-Level Security
    for table in SIMULATION_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} "
            "USING (org_id = app_current_org()) WITH CHECK (org_id = app_current_org())"
        )

    # Role Grants
    role = settings.APP_DB_ROLE
    for table in SIMULATION_TABLES:
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO {role}")


def downgrade() -> None:
    role = settings.APP_DB_ROLE
    op.execute(
        f"""
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}') THEN
            REVOKE ALL ON {", ".join(SIMULATION_TABLES)} FROM {role};
          END IF;
        END $$
        """
    )
    op.drop_table("simulation_runs")
    op.drop_table("simulation_scenarios")
    op.drop_table("simulation_snapshots")
