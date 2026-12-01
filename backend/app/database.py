"""Async SQLAlchemy engine, session factory and tenant (RLS) context.

Tenant isolation, layer 2 (layer 1 is explicit org_id filters in services):
every transaction opened by a session whose `info["org_id"]` is set runs
`set_config('app.org_id', <org>, true)`, which Postgres RLS policies read through
the `app_current_org()` SQL function.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

from sqlalchemy import MetaData, event, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Session

from app.config import settings

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


engine = create_async_engine(
    settings.DATABASE_URL,
    pool_size=settings.DB_POOL_SIZE,
    max_overflow=settings.DB_MAX_OVERFLOW,
    pool_pre_ping=True,
    echo=settings.SQL_ECHO,
)

SessionLocal = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)

_SET_TENANT_SQL = text("SELECT set_config('app.org_id', :org_id, true)")


@event.listens_for(Session, "after_begin")
def _apply_tenant_on_begin(session: Session, transaction: Any, connection: Any) -> None:
    org_id = session.info.get("org_id")
    if org_id is not None:
        connection.execute(_SET_TENANT_SQL, {"org_id": str(org_id)})


async def set_tenant(session: AsyncSession, org_id: UUID) -> None:
    """Bind the session to a tenant for this and every later transaction."""
    session.info["org_id"] = org_id
    if session.in_transaction():
        await session.execute(_SET_TENANT_SQL, {"org_id": str(org_id)})


async def get_db() -> AsyncIterator[AsyncSession]:
    """One session per request. Services commit explicitly; anything uncommitted
    is rolled back when the session closes."""
    async with SessionLocal() as session:
        yield session
