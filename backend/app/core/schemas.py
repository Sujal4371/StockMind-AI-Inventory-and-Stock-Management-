"""Shared API schemas."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Generic, TypeVar

from pydantic import BaseModel

if TYPE_CHECKING:
    from app.core.deps import PageParams

T = TypeVar("T")


class Page(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int
    page_size: int
    pages: int

    @classmethod
    def build(cls, items: list[T], total: int, params: PageParams) -> Page[T]:
        return cls(
            items=items,
            total=total,
            page=params.page,
            page_size=params.page_size,
            pages=math.ceil(total / params.page_size) if total else 0,
        )


class ErrorDetail(BaseModel):
    code: str
    message: str
    request_id: str | None = None
    params: dict[str, object] | None = None


class ErrorResponse(BaseModel):
    detail: ErrorDetail
