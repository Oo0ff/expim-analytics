"""Pydantic v2 схемы валидации для API."""

from __future__ import annotations

from datetime import date as dt_date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.fifo import rubles_to_kopeks

MAX_QTY = 1_000_000
MAX_MONEY_RUB = 1_000_000_000.0
MAX_INT64 = (1 << 63) - 1


class ReceiptCreate(BaseModel):
    """Входная модель для добавления поступления товара."""

    model_config = ConfigDict(extra="forbid")

    date: dt_date
    product_id: int = Field(gt=0)
    qty: int = Field(gt=0, le=MAX_QTY)
    unit_cost: float = Field(ge=0, le=MAX_MONEY_RUB, allow_inf_nan=False)

    @model_validator(mode="after")
    def validate_int64_bounds(self) -> ReceiptCreate:
        total_cost_kopeks = self.qty * rubles_to_kopeks(self.unit_cost)
        if total_cost_kopeks > MAX_INT64:
            raise ValueError(
                "Суммарная стоимость партии превышает допустимый предел int64."
            )
        return self


class SaleCreate(BaseModel):
    """Входная модель для добавления продажи и связанных расходов."""

    model_config = ConfigDict(extra="forbid")

    date: dt_date
    marketplace: Literal["Ozon", "WB"]
    product_id: int = Field(gt=0)
    qty: int = Field(gt=0, le=MAX_QTY)
    unit_price: float = Field(ge=0, le=MAX_MONEY_RUB, allow_inf_nan=False)
    commission: float = Field(default=0.0, ge=0, le=MAX_MONEY_RUB, allow_inf_nan=False)
    logistics: float = Field(default=0.0, ge=0, le=MAX_MONEY_RUB, allow_inf_nan=False)
    ads: float = Field(default=0.0, ge=0, le=MAX_MONEY_RUB, allow_inf_nan=False)

    @model_validator(mode="after")
    def validate_int64_bounds(self) -> SaleCreate:
        revenue_kopeks = self.qty * rubles_to_kopeks(self.unit_price)
        expenses_kopeks = (
            rubles_to_kopeks(self.commission)
            + rubles_to_kopeks(self.logistics)
            + rubles_to_kopeks(self.ads)
        )
        if revenue_kopeks > MAX_INT64:
            raise ValueError(
                "Суммарная выручка продажи превышает допустимый предел int64."
            )
        if expenses_kopeks > MAX_INT64:
            raise ValueError(
                "Сумма расходов по продаже превышает допустимый предел int64."
            )
        return self
