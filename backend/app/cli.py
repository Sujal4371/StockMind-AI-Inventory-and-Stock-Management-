"""Operational commands.

python -m app.cli db-init            # create/refresh the app DB role, then migrate to head
python -m app.cli export-openapi -o ../frontend/openapi.json
python -m app.cli enqueue-cleanup    # queue maintenance jobs (expired tokens/keys)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _sync_url(url: str) -> str:
    return url.replace("postgresql+psycopg://", "postgresql://")


def ensure_app_role(migration_url: str, role: str, password: str) -> None:
    """Create (or update the password of) the non-owner login role the API runs as."""
    import psycopg
    from psycopg import sql

    with psycopg.connect(_sync_url(migration_url), autocommit=True) as conn:
        exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
        statement = (
            "ALTER ROLE {} WITH LOGIN PASSWORD {}"
            if exists
            else ("CREATE ROLE {} WITH LOGIN PASSWORD {}")
        )
        conn.execute(sql.SQL(statement).format(sql.Identifier(role), sql.Literal(password)))
        # RLS is only a safety net if the app role cannot bypass it.
        row = conn.execute(
            "SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = %s", (role,)
        ).fetchone()
        if row and (row[0] or row[1]):
            raise RuntimeError(
                f"Role {role!r} is SUPERUSER or BYPASSRLS; the API must run as an ordinary role."
            )


def run_migrations(
    migration_url: str | None = None, revision: str = "head", *, configure_logger: bool = True
) -> None:
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.attributes["configure_logger"] = configure_logger
    if migration_url:
        cfg.attributes["url"] = migration_url
    if revision.startswith("-") or revision == "base":
        command.downgrade(cfg, revision)
    else:
        command.upgrade(cfg, revision)


def db_init() -> None:
    from app.config import settings

    ensure_app_role(settings.DATABASE_MIGRATION_URL, settings.APP_DB_ROLE, settings.APP_DB_PASSWORD)
    run_migrations(settings.DATABASE_MIGRATION_URL)
    print("Database initialised: app role ready, migrations at head.")
    if settings.SEED_DEMO_ON_INIT:
        asyncio.run(_seed_demo_if_missing())


async def _seed_demo_if_missing() -> None:
    from sqlalchemy import select

    from app.auth.models import Organization
    from app.database import SessionLocal

    async with SessionLocal() as db:
        existing = (await db.execute(select(Organization.name).where(Organization.is_demo))).first()
    if existing:
        print(f"Demo organisation already present ({existing[0]}); not seeding again.")
        return
    print("Seeding the synthetic demo organisation (about two minutes)…")
    await _seed_demo(argparse.Namespace(seed=42, weeks=156, end_date=None, email_domain=None))


def export_openapi(out: str) -> None:
    from app.main import create_app

    spec = create_app().openapi()
    Path(out).write_text(json.dumps(spec, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"OpenAPI spec written to {out}")


async def _enqueue_cleanup() -> None:
    from sqlalchemy import select

    from app.auth.models import Organization
    from app.database import SessionLocal, set_tenant
    from app.platform.jobs import enqueue

    async with SessionLocal() as db:
        await enqueue(db, "maintenance.cleanup_system", {}, org_id=None)
        await db.commit()
        org_ids = (await db.execute(select(Organization.id))).scalars().all()
    for org_id in org_ids:
        async with SessionLocal() as db:
            await set_tenant(db, org_id)
            await enqueue(db, "maintenance.cleanup_tenant", {}, org_id=org_id)
            await db.commit()
    print(f"Queued 1 system and {len(org_ids)} tenant cleanup jobs.")


async def _enqueue_alert_checks() -> None:
    from sqlalchemy import select

    import app.alerts.jobs  # noqa: F401  (registers the handler)
    from app.auth.models import Organization
    from app.database import SessionLocal, set_tenant
    from app.platform.jobs import enqueue

    async with SessionLocal() as db:
        org_ids = (await db.execute(select(Organization.id))).scalars().all()
    for org_id in org_ids:
        async with SessionLocal() as db:
            await set_tenant(db, org_id)
            await enqueue(db, "alerts.po_overdue", {}, org_id=org_id)
            await db.commit()
    print(f"Queued {len(org_ids)} overdue-PO checks.")


async def _seed_demo(args: argparse.Namespace) -> None:
    import os
    import secrets
    from datetime import date

    from app.config import settings
    from app.seed.textile_demo import DEFAULT_EMAIL_DOMAIN, generate

    chosen = settings.DEMO_USER_PASSWORD or os.environ.get("DEMO_USER_PASSWORD")
    password = chosen or f"Demo-{secrets.token_urlsafe(9)}"
    result = await generate(
        seed=args.seed,
        weeks=args.weeks,
        end_date=date.fromisoformat(args.end_date) if args.end_date else None,
        email_domain=args.email_domain or DEFAULT_EMAIL_DOMAIN,
        password=password,
        progress=print,
    )
    print(f"Demo organisation {result.org_name} ({result.org_id})")
    print(
        f"History {result.start_date} -> {result.end_date}, "
        f"{result.weeks} weeks, seed {result.seed}"
    )
    print(f"Fingerprint {result.fingerprint}")
    for table, n in result.counts.items():
        print(f"  {table:<22}{n:>8}")
    print("Users (all synthetic):")
    for email in result.user_emails.values():
        print(f"  {email}")
    if not chosen:
        print(f"Password for every demo user: {password}  (set DEMO_USER_PASSWORD to choose one)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("db-init", help="Create/refresh the app role and run migrations")
    p_openapi = sub.add_parser("export-openapi", help="Write the OpenAPI JSON spec")
    p_openapi.add_argument("-o", "--out", default="openapi.json")
    sub.add_parser("enqueue-cleanup", help="Queue maintenance jobs")
    sub.add_parser("enqueue-alert-checks", help="Queue the overdue-PO check for every tenant")
    p_seed = sub.add_parser("seed-demo", help="Create the synthetic textile demo organisation")
    p_seed.add_argument("--seed", type=int, default=42)
    p_seed.add_argument("--weeks", type=int, default=156)
    p_seed.add_argument(
        "--end-date", help="Last simulated day (YYYY-MM-DD), before today; default yesterday"
    )
    p_seed.add_argument("--email-domain", help="Domain for the demo users' e-mail addresses")
    args = parser.parse_args(argv)

    if args.command == "db-init":
        db_init()
    elif args.command == "export-openapi":
        export_openapi(args.out)
    elif args.command == "enqueue-cleanup":
        asyncio.run(_enqueue_cleanup())
    elif args.command == "enqueue-alert-checks":
        asyncio.run(_enqueue_alert_checks())
    elif args.command == "seed-demo":
        asyncio.run(_seed_demo(args))
    return 0


if __name__ == "__main__":
    sys.exit(main())
