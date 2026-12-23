"""Аналитический слой: исполнение sql/report.sql и сборка ответа /api/dashboard."""

from __future__ import annotations

from collections import defaultdict
from functools import lru_cache
from pathlib import Path
import sqlite3
from typing import Any

from app.fifo import calc_margin_pct, kopeks_to_rubles

PROJECT_ROOT = Path(__file__).resolve().parent.parent
REPORT_SQL_PATH = PROJECT_ROOT / "sql" / "report.sql"


@lru_cache(maxsize=1)
def load_report_sql() -> str:
    """Читает и кэширует основной аналитический SQL-запрос из sql/report.sql."""
    return REPORT_SQL_PATH.read_text(encoding="utf-8")


def get_products(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Возвращает список товаров согласно контракту GET /api/products."""
    rows = conn.execute(
        """
        SELECT id, sku, name, ozon_id, wb_id
        FROM products
        ORDER BY id ASC
        """
    ).fetchall()
    return [
        {
            "id": int(row["id"]),
            "sku": str(row["sku"]),
            "name": str(row["name"]),
            "ozon_id": row["ozon_id"],
            "wb_id": row["wb_id"],
        }
        for row in rows
    ]


def build_dashboard(
    conn: sqlite3.Connection,
    *,
    date_from: str | None = None,
    date_to: str | None = None,
    marketplace: str | None = None,
    product_id: int | None = None,
) -> dict[str, Any]:
    """Формирует полный JSON-ответ для GET /api/dashboard строго по контракту."""
    report_sql = load_report_sql()
    params = {
        "date_from": date_from,
        "date_to": date_to,
        "marketplace": marketplace,
        "product_id": product_id,
    }
    report_rows = conn.execute(report_sql, params).fetchall()

    # Детализация FIFO-партий для каждой продажи в выборке (JOIN вместо IN(...)).
    allocations_by_sale: dict[int, list[dict[str, Any]]] = defaultdict(list)
    if report_rows:
        alloc_rows = conn.execute(
            """
            SELECT
                fa.sale_id,
                fa.receipt_id,
                r.date AS receipt_date,
                fa.qty,
                fa.unit_cost_kopeks,
                fa.total_cost_kopeks
            FROM fifo_allocations fa
            INNER JOIN sales s
                ON s.id = fa.sale_id
            INNER JOIN receipts r
                ON r.id = fa.receipt_id
            WHERE (:date_from IS NULL OR s.date >= :date_from)
              AND (:date_to IS NULL OR s.date <= :date_to)
              AND (:marketplace IS NULL OR s.marketplace = :marketplace)
              AND (:product_id IS NULL OR s.product_id = :product_id)
            ORDER BY fa.sale_id ASC, r.date ASC, fa.receipt_id ASC, fa.id ASC
            """,
            params,
        ).fetchall()
        for arow in alloc_rows:
            allocations_by_sale[int(arow["sale_id"])].append(
                {
                    "receipt_id": int(arow["receipt_id"]),
                    "receipt_date": str(arow["receipt_date"]),
                    "qty": int(arow["qty"]),
                    "unit_cost": kopeks_to_rubles(int(arow["unit_cost_kopeks"])),
                    "total_cost": kopeks_to_rubles(int(arow["total_cost_kopeks"])),
                }
            )

    # Агрегация поступлений и остатков на дату date_to (или текущую полноту БД).
    receipt_rows = conn.execute(
        """
        SELECT
            r.id,
            r.date,
            r.product_id,
            p.name AS product_name,
            r.qty,
            r.unit_cost_kopeks,
            COALESCE(used.allocated_qty, 0) AS allocated_qty
        FROM receipts r
        INNER JOIN products p
            ON p.id = r.product_id
        LEFT JOIN (
            SELECT
                fa.receipt_id,
                SUM(fa.qty) AS allocated_qty
            FROM fifo_allocations fa
            INNER JOIN sales s
                ON s.id = fa.sale_id
            WHERE (:date_to IS NULL OR s.date <= :date_to)
            GROUP BY fa.receipt_id
        ) used
            ON used.receipt_id = r.id
        WHERE (:date_to IS NULL OR r.date <= :date_to)
          AND (:product_id IS NULL OR r.product_id = :product_id)
        ORDER BY r.date ASC, r.id ASC
        """,
        {"date_to": date_to, "product_id": product_id},
    ).fetchall()

    inventory_batches: list[dict[str, Any]] = []
    receipts: list[dict[str, Any]] = []
    stock_by_product: dict[int, dict[str, int]] = defaultdict(
        lambda: {"qty": 0, "value_kopeks": 0}
    )
    total_inventory_qty = 0
    total_inventory_value_kopeks = 0

    for rrow in receipt_rows:
        rid = int(rrow["id"])
        pid = int(rrow["product_id"])
        initial_qty = int(rrow["qty"])
        allocated_qty = int(rrow["allocated_qty"])
        remaining_qty = initial_qty - allocated_qty
        if remaining_qty < 0:
            raise RuntimeError(
                f"Нарушен инвариант остатков FIFO для партии id={rid}: "
                f"списано {allocated_qty} шт. при поступлении {initial_qty} шт."
            )
        unit_cost_kopeks = int(rrow["unit_cost_kopeks"])
        total_cost_kopeks = initial_qty * unit_cost_kopeks
        remaining_value_kopeks = remaining_qty * unit_cost_kopeks

        receipts.append(
            {
                "id": rid,
                "date": str(rrow["date"]),
                "product_id": pid,
                "product_name": str(rrow["product_name"]),
                "qty": initial_qty,
                "unit_cost": kopeks_to_rubles(unit_cost_kopeks),
                "total_cost": kopeks_to_rubles(total_cost_kopeks),
                "remaining_qty": remaining_qty,
            }
        )

        if remaining_qty > 0:
            inventory_batches.append(
                {
                    "receipt_id": rid,
                    "date": str(rrow["date"]),
                    "product_id": pid,
                    "product_name": str(rrow["product_name"]),
                    "initial_qty": initial_qty,
                    "remaining_qty": remaining_qty,
                    "unit_cost": kopeks_to_rubles(unit_cost_kopeks),
                    "remaining_value": kopeks_to_rubles(remaining_value_kopeks),
                }
            )
            stock_by_product[pid]["qty"] += remaining_qty
            stock_by_product[pid]["value_kopeks"] += remaining_value_kopeks
            total_inventory_qty += remaining_qty
            total_inventory_value_kopeks += remaining_value_kopeks

    # Итоги, продажи и срезы (все промежуточные суммы строго в int копейках).
    total_revenue_kopeks = 0
    total_cogs_kopeks = 0
    total_commission_kopeks = 0
    total_logistics_kopeks = 0
    total_ads_kopeks = 0
    total_expenses_kopeks = 0

    sales_list: list[dict[str, Any]] = []
    prod_agg: dict[int, dict[str, int]] = defaultdict(
        lambda: {
            "sold_qty": 0,
            "revenue_kopeks": 0,
            "cogs_kopeks": 0,
            "expenses_kopeks": 0,
            "profit_kopeks": 0,
        }
    )
    mp_agg: dict[str, dict[str, int]] = defaultdict(
        lambda: {
            "orders_count": 0,
            "sold_qty": 0,
            "revenue_kopeks": 0,
            "cogs_kopeks": 0,
            "expenses_kopeks": 0,
            "profit_kopeks": 0,
        }
    )

    for row in report_rows:
        sale_id = int(row["sale_id"])
        pid = int(row["product_id"])
        mp = str(row["marketplace"])
        qty = int(row["qty"])
        unit_price_kopeks = int(row["unit_price_kopeks"])
        revenue_kopeks = int(row["revenue_kopeks"])
        cogs_kopeks = int(row["cogs_kopeks"])
        commission_kopeks = int(row["commission_kopeks"])
        logistics_kopeks = int(row["logistics_kopeks"])
        ads_kopeks = int(row["ads_kopeks"])
        expenses_kopeks = int(row["total_expenses_kopeks"])
        profit_kopeks = int(row["profit_kopeks"])

        total_revenue_kopeks += revenue_kopeks
        total_cogs_kopeks += cogs_kopeks
        total_commission_kopeks += commission_kopeks
        total_logistics_kopeks += logistics_kopeks
        total_ads_kopeks += ads_kopeks
        total_expenses_kopeks += expenses_kopeks

        p_acc = prod_agg[pid]
        p_acc["sold_qty"] += qty
        p_acc["revenue_kopeks"] += revenue_kopeks
        p_acc["cogs_kopeks"] += cogs_kopeks
        p_acc["expenses_kopeks"] += expenses_kopeks
        p_acc["profit_kopeks"] += profit_kopeks

        m_acc = mp_agg[mp]
        m_acc["orders_count"] += 1
        m_acc["sold_qty"] += qty
        m_acc["revenue_kopeks"] += revenue_kopeks
        m_acc["cogs_kopeks"] += cogs_kopeks
        m_acc["expenses_kopeks"] += expenses_kopeks
        m_acc["profit_kopeks"] += profit_kopeks

        sales_list.append(
            {
                "id": sale_id,
                "date": str(row["date"]),
                "marketplace": mp,
                "product_id": pid,
                "product_name": str(row["product_name"]),
                "qty": qty,
                "unit_price": kopeks_to_rubles(unit_price_kopeks),
                "revenue": kopeks_to_rubles(revenue_kopeks),
                "cogs": kopeks_to_rubles(cogs_kopeks),
                "commission": kopeks_to_rubles(commission_kopeks),
                "logistics": kopeks_to_rubles(logistics_kopeks),
                "ads": kopeks_to_rubles(ads_kopeks),
                "total_expenses": kopeks_to_rubles(expenses_kopeks),
                "profit": kopeks_to_rubles(profit_kopeks),
                "margin_pct": calc_margin_pct(profit_kopeks, revenue_kopeks),
                "fifo_allocations": allocations_by_sale.get(sale_id, []),
            }
        )

    total_profit_kopeks = (
        total_revenue_kopeks - total_cogs_kopeks - total_expenses_kopeks
    )

    product_rows = conn.execute(
        """
        SELECT id, sku, name
        FROM products
        WHERE (:product_id IS NULL OR id = :product_id)
        ORDER BY id ASC
        """,
        {"product_id": product_id},
    ).fetchall()

    by_product: list[dict[str, Any]] = []
    for prow in product_rows:
        pid = int(prow["id"])
        p_acc = prod_agg[pid]
        p_stock = stock_by_product[pid]
        by_product.append(
            {
                "product_id": pid,
                "sku": str(prow["sku"]),
                "product_name": str(prow["name"]),
                "sold_qty": p_acc["sold_qty"],
                "revenue": kopeks_to_rubles(p_acc["revenue_kopeks"]),
                "cogs": kopeks_to_rubles(p_acc["cogs_kopeks"]),
                "expenses": kopeks_to_rubles(p_acc["expenses_kopeks"]),
                "profit": kopeks_to_rubles(p_acc["profit_kopeks"]),
                "margin_pct": calc_margin_pct(
                    p_acc["profit_kopeks"], p_acc["revenue_kopeks"]
                ),
                "stock_qty": p_stock["qty"],
                "stock_value": kopeks_to_rubles(p_stock["value_kopeks"]),
            }
        )

    by_marketplace = [
        {
            "marketplace": mp,
            "orders_count": acc["orders_count"],
            "sold_qty": acc["sold_qty"],
            "revenue": kopeks_to_rubles(acc["revenue_kopeks"]),
            "cogs": kopeks_to_rubles(acc["cogs_kopeks"]),
            "expenses": kopeks_to_rubles(acc["expenses_kopeks"]),
            "profit": kopeks_to_rubles(acc["profit_kopeks"]),
            "margin_pct": calc_margin_pct(
                acc["profit_kopeks"], acc["revenue_kopeks"]
            ),
        }
        for mp, acc in sorted(
            mp_agg.items(),
            key=lambda item: (-item[1]["revenue_kopeks"], item[0]),
        )
    ]

    return {
        "filters": {
            "date_from": date_from,
            "date_to": date_to,
            "marketplace": marketplace,
            "product_id": product_id,
        },
        "summary": {
            "revenue": kopeks_to_rubles(total_revenue_kopeks),
            "cogs": kopeks_to_rubles(total_cogs_kopeks),
            "expenses": kopeks_to_rubles(total_expenses_kopeks),
            "expenses_breakdown": {
                "commission": kopeks_to_rubles(total_commission_kopeks),
                "logistics": kopeks_to_rubles(total_logistics_kopeks),
                "ads": kopeks_to_rubles(total_ads_kopeks),
            },
            "profit": kopeks_to_rubles(total_profit_kopeks),
            "margin_pct": calc_margin_pct(
                total_profit_kopeks, total_revenue_kopeks
            ),
            "inventory_qty": total_inventory_qty,
            "inventory_value": kopeks_to_rubles(total_inventory_value_kopeks),
        },
        "by_product": by_product,
        "by_marketplace": by_marketplace,
        "inventory_batches": inventory_batches,
        "receipts": receipts,
        "sales": sales_list,
    }
