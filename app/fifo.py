"""Денежная арифметика в копейках и детерминированный расчёт FIFO."""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
import sqlite3


class InsufficientStockError(Exception):
    """Исключение при нехватке товарного остатка на дату продажи."""

    def __init__(
        self,
        *,
        product_id: int,
        product_name: str,
        sale_date: str,
        requested: int,
        available: int,
    ) -> None:
        self.product_id = product_id
        self.product_name = product_name
        self.sale_date = sale_date
        self.requested = requested
        self.available = available
        message = (
            f"Недостаточно остатка товара «{product_name}» на дату {sale_date}: "
            f"нужно {requested} шт., доступно {available} шт."
        )
        super().__init__(message)


def rubles_to_kopeks(value: float | int | str | Decimal) -> int:
    """Конвертирует сумму в рублях в целые копейки без float-погрешностей."""
    dec = Decimal(str(value)) * Decimal("100")
    return int(dec.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def kopeks_to_rubles(kopeks: int) -> float:
    """Конвертирует целые копейки в рубли с точностью до 2 знаков."""
    return round(kopeks / 100, 2)


def calc_margin_pct(profit_kopeks: int, revenue_kopeks: int) -> float:
    """Вычисляет маржинальность в процентах с округлением до 2 знаков."""
    if revenue_kopeks <= 0:
        return 0.0
    return round((profit_kopeks / revenue_kopeks) * 100, 2)


def recalculate_fifo(
    conn: sqlite3.Connection,
    product_id: int | None = None,
) -> None:
    """Пересчитывает таблицу fifo_allocations в текущей транзакции.

    Если передан ``product_id``, пересчитываются только списания указанного товара.
    При ``product_id=None`` выполняется полный пересчёт по всем товарам.

    Правила:
    - Для каждого товара поступления и продажи сортируются строго по (date ASC, id ASC).
    - Для продажи списываются только партии с receipt.date <= sale.date и remaining > 0.
    - При нехватке остатка поднимается InsufficientStockError (caller делает ROLLBACK).
    """
    if product_id is None:
        conn.execute("DELETE FROM fifo_allocations")
        products = conn.execute(
            "SELECT id, name FROM products ORDER BY id ASC"
        ).fetchall()
    else:
        conn.execute(
            """
            DELETE FROM fifo_allocations
            WHERE sale_id IN (
                SELECT id FROM sales WHERE product_id = ?
            )
            """,
            (product_id,),
        )
        products = conn.execute(
            "SELECT id, name FROM products WHERE id = ? ORDER BY id ASC",
            (product_id,),
        ).fetchall()

    allocations_to_insert: list[tuple[int, int, int, int, int]] = []

    for product in products:
        product_id = int(product["id"])
        product_name = str(product["name"])

        receipt_rows = conn.execute(
            """
            SELECT id, date, qty, unit_cost_kopeks
            FROM receipts
            WHERE product_id = ?
            ORDER BY date ASC, id ASC
            """,
            (product_id,),
        ).fetchall()

        batches = [
            {
                "id": int(row["id"]),
                "date": str(row["date"]),
                "remaining": int(row["qty"]),
                "unit_cost_kopeks": int(row["unit_cost_kopeks"]),
            }
            for row in receipt_rows
        ]

        sale_rows = conn.execute(
            """
            SELECT id, date, qty
            FROM sales
            WHERE product_id = ?
            ORDER BY date ASC, id ASC
            """,
            (product_id,),
        ).fetchall()

        for sale in sale_rows:
            sale_id = int(sale["id"])
            sale_date = str(sale["date"])
            needed = int(sale["qty"])

            eligible = [
                batch
                for batch in batches
                if batch["date"] <= sale_date and batch["remaining"] > 0
            ]
            available = sum(batch["remaining"] for batch in eligible)

            if available < needed:
                raise InsufficientStockError(
                    product_id=product_id,
                    product_name=product_name,
                    sale_date=sale_date,
                    requested=needed,
                    available=available,
                )

            for batch in eligible:
                if needed == 0:
                    break
                take = min(needed, batch["remaining"])
                batch["remaining"] -= take
                needed -= take
                unit_cost_kopeks = batch["unit_cost_kopeks"]
                total_cost_kopeks = take * unit_cost_kopeks
                allocations_to_insert.append(
                    (
                        sale_id,
                        batch["id"],
                        take,
                        unit_cost_kopeks,
                        total_cost_kopeks,
                    )
                )

    if allocations_to_insert:
        conn.executemany(
            """
            INSERT INTO fifo_allocations (
                sale_id,
                receipt_id,
                qty,
                unit_cost_kopeks,
                total_cost_kopeks
            )
            VALUES (?, ?, ?, ?, ?)
            """,
            allocations_to_insert,
        )
