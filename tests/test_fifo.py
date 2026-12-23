"""Автотесты финансового ядра FIFO, аналитического SQL и HTTP API."""

from __future__ import annotations

from pathlib import Path
import sys
from typing import Iterator

from fastapi.testclient import TestClient
import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.main import app


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """Создаёт изолированный TestClient со своей временной SQLite-базой."""
    db_file = tmp_path / "test_analytics.db"
    monkeypatch.setenv("DB_PATH", str(db_file))
    with TestClient(app) as test_client:
        yield test_client


def _assert_financial_invariants(dashboard: dict) -> None:
    """Проверяет базовые инварианты финансового ядра."""
    summary = dashboard["summary"]
    assert summary["profit"] == pytest.approx(
        round(summary["revenue"] - summary["cogs"] - summary["expenses"], 2)
    )

    exp = summary["expenses_breakdown"]
    assert summary["expenses"] == pytest.approx(
        round(exp["commission"] + exp["logistics"] + exp["ads"], 2)
    )

    for sale in dashboard["sales"]:
        alloc_qty = sum(a["qty"] for a in sale["fifo_allocations"])
        assert alloc_qty == sale["qty"]
        alloc_cost = sum(a["total_cost"] for a in sale["fifo_allocations"])
        assert alloc_cost == pytest.approx(sale["cogs"])
        assert sale["profit"] == pytest.approx(
            round(sale["revenue"] - sale["cogs"] - sale["total_expenses"], 2)
        )

    # Инвариант баланса партий по каждому товару (при отсутствии фильтров по периоду/площадке).
    filters = dashboard["filters"]
    if not any(filters.values()):
        receipt_qty_by_product: dict[int, int] = {}
        remaining_qty_by_product: dict[int, int] = {}
        for r in dashboard["receipts"]:
            pid = r["product_id"]
            receipt_qty_by_product[pid] = receipt_qty_by_product.get(pid, 0) + r["qty"]
            remaining_qty_by_product[pid] = (
                remaining_qty_by_product.get(pid, 0) + r["remaining_qty"]
            )
        sold_qty_by_product: dict[int, int] = {}
        for s in dashboard["sales"]:
            pid = s["product_id"]
            sold_qty_by_product[pid] = sold_qty_by_product.get(pid, 0) + s["qty"]

        for pid, rec_qty in receipt_qty_by_product.items():
            assert (
                remaining_qty_by_product.get(pid, 0) + sold_qty_by_product.get(pid, 0)
                == rec_qty
            )


def test_seed_reference_values_and_contract(client: TestClient) -> None:
    """Тест 1: эталонные цифры seed-данных и структура JSON-контракта."""
    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}

    products = client.get("/api/products")
    assert products.status_code == 200
    assert products.json() == [
        {
            "id": 1,
            "sku": "PROD-A",
            "name": "Товар А",
            "ozon_id": "OZ-1001",
            "wb_id": "WB-2001",
        },
        {
            "id": 2,
            "sku": "PROD-B",
            "name": "Товар Б",
            "ozon_id": "OZ-1002",
            "wb_id": "WB-2002",
        },
    ]

    resp = client.get("/api/dashboard")
    assert resp.status_code == 200
    data = resp.json()

    assert set(data.keys()) == {
        "filters",
        "summary",
        "by_product",
        "by_marketplace",
        "inventory_batches",
        "receipts",
        "sales",
    }
    assert data["filters"] == {
        "date_from": None,
        "date_to": None,
        "marketplace": None,
        "product_id": None,
    }

    summary = data["summary"]
    assert summary["revenue"] == 6900.0
    assert summary["cogs"] == 4000.0
    assert summary["expenses"] == 1290.0
    assert summary["expenses_breakdown"] == {
        "commission": 690.0,
        "logistics": 270.0,
        "ads": 330.0,
    }
    assert summary["profit"] == 1610.0
    assert summary["margin_pct"] == 23.33
    assert summary["inventory_qty"] == 4
    assert summary["inventory_value"] == 2800.0

    # Проверка срезов by_product и by_marketplace
    by_prod = {item["product_id"]: item for item in data["by_product"]}
    assert by_prod[1] == {
        "product_id": 1,
        "sku": "PROD-A",
        "product_name": "Товар А",
        "sold_qty": 3,
        "revenue": 4500.0,
        "cogs": 2800.0,
        "expenses": 850.0,
        "profit": 850.0,
        "margin_pct": 18.89,
        "stock_qty": 1,
        "stock_value": 1000.0,
    }
    assert by_prod[2] == {
        "product_id": 2,
        "sku": "PROD-B",
        "product_name": "Товар Б",
        "sold_qty": 2,
        "revenue": 2400.0,
        "cogs": 1200.0,
        "expenses": 440.0,
        "profit": 760.0,
        "margin_pct": 31.67,
        "stock_qty": 3,
        "stock_value": 1800.0,
    }

    by_mp = {item["marketplace"]: item for item in data["by_marketplace"]}
    assert by_mp["Ozon"] == {
        "marketplace": "Ozon",
        "orders_count": 2,
        "sold_qty": 4,
        "revenue": 5400.0,
        "cogs": 3000.0,
        "expenses": 990.0,
        "profit": 1410.0,
        "margin_pct": 26.11,
    }
    assert by_mp["WB"] == {
        "marketplace": "WB",
        "orders_count": 1,
        "sold_qty": 1,
        "revenue": 1500.0,
        "cogs": 1000.0,
        "expenses": 300.0,
        "profit": 200.0,
        "margin_pct": 13.33,
    }

    # Проверка FIFO-аллокации продажи от 2025-12-05 (1×800 + 1×1000)
    sale_1 = data["sales"][0]
    assert sale_1["date"] == "2025-12-05"
    assert sale_1["cogs"] == 1800.0
    assert sale_1["profit"] == 650.0
    assert sale_1["margin_pct"] == 21.67
    assert sale_1["fifo_allocations"] == [
        {
            "receipt_id": 1,
            "receipt_date": "2025-12-01",
            "qty": 1,
            "unit_cost": 800.0,
            "total_cost": 800.0,
        },
        {
            "receipt_id": 2,
            "receipt_date": "2025-12-03",
            "qty": 1,
            "unit_cost": 1000.0,
            "total_cost": 1000.0,
        },
    ]

    assert data["inventory_batches"] == [
        {
            "receipt_id": 2,
            "date": "2025-12-03",
            "product_id": 1,
            "product_name": "Товар А",
            "initial_qty": 3,
            "remaining_qty": 1,
            "unit_cost": 1000.0,
            "remaining_value": 1000.0,
        },
        {
            "receipt_id": 3,
            "date": "2025-12-04",
            "product_id": 2,
            "product_name": "Товар Б",
            "initial_qty": 5,
            "remaining_qty": 3,
            "unit_cost": 600.0,
            "remaining_value": 1800.0,
        },
    ]

    _assert_financial_invariants(data)


def test_new_sale_crosses_fifo_batch_boundary(client: TestClient) -> None:
    """Тест 2: добавление поступления и продажи с переходом через границу партий."""
    rec_resp = client.post(
        "/api/receipts",
        json={
            "date": "2025-12-08",
            "product_id": 1,
            "qty": 5,
            "unit_cost": 950.0,
        },
    )
    assert rec_resp.status_code == 201
    assert rec_resp.json() == {"id": 4, "status": "ok"}

    # У Товара А осталось 1 шт по 1000 ₽ (партия id=2) и 5 шт по 950 ₽ (партия id=4).
    # Продаём 3 шт -> ожидаем 1×1000 + 2×950 = 2900 ₽ себестоимости.
    sale_resp = client.post(
        "/api/sales",
        json={
            "date": "2025-12-09",
            "marketplace": "WB",
            "product_id": 1,
            "qty": 3,
            "unit_price": 1600.0,
            "commission": 480.0,
            "logistics": 150.0,
            "ads": 100.0,
        },
    )
    assert sale_resp.status_code == 201
    assert sale_resp.json() == {"id": 4, "status": "ok"}

    data = client.get("/api/dashboard").json()
    sale_4 = data["sales"][-1]
    assert sale_4["id"] == 4
    assert sale_4["revenue"] == 4800.0
    assert sale_4["cogs"] == 2900.0
    assert sale_4["total_expenses"] == 730.0
    assert sale_4["profit"] == 1170.0
    assert sale_4["fifo_allocations"] == [
        {
            "receipt_id": 2,
            "receipt_date": "2025-12-03",
            "qty": 1,
            "unit_cost": 1000.0,
            "total_cost": 1000.0,
        },
        {
            "receipt_id": 4,
            "receipt_date": "2025-12-08",
            "qty": 2,
            "unit_cost": 950.0,
            "total_cost": 1900.0,
        },
    ]

    # Остатки: Товар А = 3 шт × 950 (2850 ₽), Товар Б = 3 шт × 600 (1800 ₽) -> 6 шт, 4650 ₽.
    assert data["summary"]["inventory_qty"] == 6
    assert data["summary"]["inventory_value"] == 4650.0
    assert data["summary"]["revenue"] == 11700.0
    assert data["summary"]["cogs"] == 6900.0
    assert data["summary"]["expenses"] == 2020.0
    assert data["summary"]["profit"] == 2780.0

    _assert_financial_invariants(data)


def test_retroactive_receipt_recalculates_cogs(client: TestClient) -> None:
    """Тест 3: поступление задним числом автоматически пересчитывает себестоимость продаж."""
    # Добавляем 2 шт Товара А по 500 ₽ датой 2025-12-02 (между 01.12 и 03.12).
    resp = client.post(
        "/api/receipts",
        json={
            "date": "2025-12-02",
            "product_id": 1,
            "qty": 2,
            "unit_cost": 500.0,
        },
    )
    assert resp.status_code == 201
    new_receipt_id = resp.json()["id"]

    data = client.get("/api/dashboard").json()
    sales = {s["id"]: s for s in data["sales"]}

    # Продажа 1 (05.12, 2 шт Товара А): теперь 1×800 (01.12) + 1×500 (02.12) = 1300 ₽
    assert sales[1]["cogs"] == 1300.0
    assert sales[1]["fifo_allocations"] == [
        {
            "receipt_id": 1,
            "receipt_date": "2025-12-01",
            "qty": 1,
            "unit_cost": 800.0,
            "total_cost": 800.0,
        },
        {
            "receipt_id": new_receipt_id,
            "receipt_date": "2025-12-02",
            "qty": 1,
            "unit_cost": 500.0,
            "total_cost": 500.0,
        },
    ]

    # Продажа 2 (06.12, 1 шт Товара А): теперь 1×500 (02.12) = 500 ₽
    assert sales[2]["cogs"] == 500.0
    assert sales[2]["fifo_allocations"] == [
        {
            "receipt_id": new_receipt_id,
            "receipt_date": "2025-12-02",
            "qty": 1,
            "unit_cost": 500.0,
            "total_cost": 500.0,
        }
    ]

    # Итоговая себестоимость: 1300 + 500 + 1200 = 3000 ₽, прибыль: 6900 - 3000 - 1290 = 2610 ₽
    assert data["summary"]["cogs"] == 3000.0
    assert data["summary"]["profit"] == 2610.0
    # В остатке Товара А теперь все 3 шт из партии 03.12 по 1000 ₽ + 3 шт Б по 600 ₽ = 4800 ₽
    assert data["summary"]["inventory_qty"] == 6
    assert data["summary"]["inventory_value"] == 4800.0

    _assert_financial_invariants(data)


def test_insufficient_stock_returns_400_and_rolls_back(client: TestClient) -> None:
    """Тест 4: нехватка остатка возвращает HTTP 400 и откатывает транзакцию."""
    before = client.get("/api/dashboard").json()

    # У Товара А в остатке всего 1 шт -> попытка продать 2 шт должна упасть с 400.
    bad_resp = client.post(
        "/api/sales",
        json={
            "date": "2025-12-08",
            "marketplace": "Ozon",
            "product_id": 1,
            "qty": 2,
            "unit_price": 1500.0,
            "commission": 300.0,
            "logistics": 100.0,
            "ads": 50.0,
        },
    )
    assert bad_resp.status_code == 400
    assert "detail" in bad_resp.json()
    assert "Товар А" in bad_resp.json()["detail"]

    # Продажа задним числом, ломающая последующую продажу 06.12, тоже должна откатиться.
    retro_bad_resp = client.post(
        "/api/sales",
        json={
            "date": "2025-12-05",
            "marketplace": "WB",
            "product_id": 1,
            "qty": 2,
            "unit_price": 1500.0,
            "commission": 150.0,
            "logistics": 50.0,
            "ads": 50.0,
        },
    )
    assert retro_bad_resp.status_code == 400
    assert "2025-12-06" in retro_bad_resp.json()["detail"]

    after = client.get("/api/dashboard").json()
    assert after == before


def test_filters_preserve_historical_fifo_cogs(client: TestClient) -> None:
    """Тест 5: фильтрация по периоду и площадке сохраняет историческую себестоимость FIFO."""
    resp = client.get(
        "/api/dashboard",
        params={
            "date_from": "2025-12-06",
            "date_to": "2025-12-06",
            "marketplace": "WB",
        },
    )
    assert resp.status_code == 200
    data = resp.json()

    assert data["filters"] == {
        "date_from": "2025-12-06",
        "date_to": "2025-12-06",
        "marketplace": "WB",
        "product_id": None,
    }
    assert len(data["sales"]) == 1
    sale = data["sales"][0]
    assert sale["date"] == "2025-12-06"
    assert sale["marketplace"] == "WB"
    # Себестоимость продажи от 06.12 остаётся 1000 ₽ (из партии 03.12), а не 800 ₽.
    assert sale["cogs"] == 1000.0
    assert sale["fifo_allocations"] == [
        {
            "receipt_id": 2,
            "receipt_date": "2025-12-03",
            "qty": 1,
            "unit_cost": 1000.0,
            "total_cost": 1000.0,
        }
    ]
    assert data["summary"]["revenue"] == 1500.0
    assert data["summary"]["cogs"] == 1000.0
    assert data["summary"]["expenses"] == 300.0
    assert data["summary"]["profit"] == 200.0
    assert data["summary"]["margin_pct"] == 13.33
    # Остатки на конец дня 2025-12-06: Товар А = 1 шт × 1000 ₽, Товар Б = 5 шт × 600 ₽ (продажа 07.12 ещё не произошла).
    assert data["summary"]["inventory_qty"] == 6
    assert data["summary"]["inventory_value"] == 4000.0

    _assert_financial_invariants(data)


def test_reset_restores_seed_state(client: TestClient) -> None:
    """Дополнительный тест: POST /api/reset возвращает БД к эталонному состоянию."""
    client.post(
        "/api/receipts",
        json={"date": "2025-12-08", "product_id": 1, "qty": 5, "unit_cost": 950.0},
    )
    reset_resp = client.post("/api/reset")
    assert reset_resp.status_code == 200
    assert reset_resp.json() == {"status": "reset"}

    data = client.get("/api/dashboard").json()
    assert data["summary"]["revenue"] == 6900.0
    assert data["summary"]["cogs"] == 4000.0
    assert data["summary"]["inventory_qty"] == 4
    assert data["summary"]["inventory_value"] == 2800.0
    assert len(data["receipts"]) == 3
    assert len(data["sales"]) == 3


@pytest.mark.parametrize(
    ("endpoint", "payload"),
    [
        (
            "/api/receipts",
            {"date": "2025-12-08", "product_id": 1, "qty": 0, "unit_cost": 100.0},
        ),
        (
            "/api/receipts",
            {"date": "2025-12-08", "product_id": 1, "qty": -2, "unit_cost": 100.0},
        ),
        (
            "/api/receipts",
            {"date": "2025-12-08", "product_id": 1, "qty": 1, "unit_cost": -1.0},
        ),
        (
            "/api/receipts",
            {"date": "2025-12-08", "product_id": 1, "qty": 1_000_001, "unit_cost": 10.0},
        ),
        (
            "/api/receipts",
            {"date": "2025-12-08", "product_id": 1, "qty": 1, "unit_cost": 1e18},
        ),
        (
            "/api/receipts",
            {
                "date": "2025-12-08",
                "product_id": 1,
                "qty": 1,
                "unit_cost": 100.0,
                "extra_field": 1,
            },
        ),
        (
            "/api/sales",
            {
                "date": "2025-12-08",
                "marketplace": "Yandex",
                "product_id": 1,
                "qty": 1,
                "unit_price": 1000.0,
            },
        ),
        (
            "/api/sales",
            {
                "date": "2025-12-08",
                "marketplace": "Ozon",
                "product_id": 1,
                "qty": 0,
                "unit_price": 1000.0,
            },
        ),
        (
            "/api/sales",
            {
                "date": "2025-12-08",
                "marketplace": "Ozon",
                "product_id": 1,
                "qty": 1,
                "unit_price": -10.0,
            },
        ),
        (
            "/api/sales",
            {
                "date": "2025-12-08",
                "marketplace": "WB",
                "product_id": 1,
                "qty": 1,
                "unit_price": 1000.0,
                "commission": -5.0,
            },
        ),
        (
            "/api/sales",
            {
                "date": "2025-12-08",
                "marketplace": "WB",
                "product_id": 1,
                "qty": 1,
                "unit_price": 1000.0,
                "logistics": -5.0,
            },
        ),
        (
            "/api/sales",
            {
                "date": "2025-12-08",
                "marketplace": "WB",
                "product_id": 1,
                "qty": 1,
                "unit_price": 1000.0,
                "ads": -5.0,
            },
        ),
        (
            "/api/sales",
            {
                "date": "2025-12-08",
                "marketplace": "Ozon",
                "product_id": 1,
                "qty": 1,
                "unit_price": 1e18,
            },
        ),
        (
            "/api/sales",
            {
                "date": "2025-12-08",
                "marketplace": "Ozon",
                "product_id": 1,
                "qty": 1_000_001,
                "unit_price": 100.0,
            },
        ),
        (
            "/api/sales",
            {
                "date": "2025-12-08",
                "marketplace": "Ozon",
                "product_id": 1,
                "qty": 1,
                "unit_price": 1_000_000_001.0,
            },
        ),
    ],
)
def test_validation_errors_return_422(
    client: TestClient, endpoint: str, payload: dict
) -> None:
    """Граничная валидация Pydantic возвращает HTTP 422, а не HTTP 500."""
    resp = client.post(endpoint, json=payload)
    assert resp.status_code == 422


def test_unknown_product_returns_404(client: TestClient) -> None:
    """Несуществующий product_id возвращает HTTP 404 на создании поступлений и продаж."""
    r1 = client.post(
        "/api/receipts",
        json={"date": "2025-12-08", "product_id": 999, "qty": 1, "unit_cost": 100.0},
    )
    assert r1.status_code == 404

    r2 = client.post(
        "/api/sales",
        json={
            "date": "2025-12-08",
            "marketplace": "Ozon",
            "product_id": 999,
            "qty": 1,
            "unit_price": 500.0,
        },
    )
    assert r2.status_code == 404


def test_same_day_fifo_ordering_by_date_then_id(client: TestClient) -> None:
    """При нескольких операциях в одну дату списание строго следует (date ASC, id ASC)."""
    # Для Товара А уже есть остаток 1 шт из партии id=2 (2025-12-03, 1000 ₽).
    r1 = client.post(
        "/api/receipts",
        json={"date": "2025-12-08", "product_id": 1, "qty": 2, "unit_cost": 700.0},
    )
    r2 = client.post(
        "/api/receipts",
        json={"date": "2025-12-08", "product_id": 1, "qty": 2, "unit_cost": 900.0},
    )
    assert r1.status_code == 201 and r2.status_code == 201
    r1_id, r2_id = r1.json()["id"], r2.json()["id"]

    # Две продажи в ту же дату 2025-12-08:
    # Продажа A (2 шт) должна взять: 1×1000 (партия 2) + 1×700 (партия r1) = 1700 ₽.
    # Продажа B (2 шт) должна взять: 1×700 (партия r1) + 1×900 (партия r2) = 1600 ₽.
    s1 = client.post(
        "/api/sales",
        json={
            "date": "2025-12-08",
            "marketplace": "Ozon",
            "product_id": 1,
            "qty": 2,
            "unit_price": 1500.0,
        },
    )
    s2 = client.post(
        "/api/sales",
        json={
            "date": "2025-12-08",
            "marketplace": "WB",
            "product_id": 1,
            "qty": 2,
            "unit_price": 1600.0,
        },
    )
    assert s1.status_code == 201 and s2.status_code == 201
    s1_id, s2_id = s1.json()["id"], s2.json()["id"]

    data = client.get("/api/dashboard").json()
    sales = {s["id"]: s for s in data["sales"]}

    assert sales[s1_id]["cogs"] == 1700.0
    assert sales[s1_id]["fifo_allocations"] == [
        {
            "receipt_id": 2,
            "receipt_date": "2025-12-03",
            "qty": 1,
            "unit_cost": 1000.0,
            "total_cost": 1000.0,
        },
        {
            "receipt_id": r1_id,
            "receipt_date": "2025-12-08",
            "qty": 1,
            "unit_cost": 700.0,
            "total_cost": 700.0,
        },
    ]

    assert sales[s2_id]["cogs"] == 1600.0
    assert sales[s2_id]["fifo_allocations"] == [
        {
            "receipt_id": r1_id,
            "receipt_date": "2025-12-08",
            "qty": 1,
            "unit_cost": 700.0,
            "total_cost": 700.0,
        },
        {
            "receipt_id": r2_id,
            "receipt_date": "2025-12-08",
            "qty": 1,
            "unit_cost": 900.0,
            "total_cost": 900.0,
        },
    ]

    _assert_financial_invariants(data)


def test_zero_price_sale_and_fractional_kopeks_precision(client: TestClient) -> None:
    """Нулевая цена допустима, а дробные копейки округляются по ROUND_HALF_UP."""
    # Поступление по 100.125 ₽ -> 10013 коп. (100.13 ₽).
    r1 = client.post(
        "/api/receipts",
        json={"date": "2025-12-08", "product_id": 1, "qty": 1, "unit_cost": 100.125},
    )
    # Поступление по 19.99 ₽ -> 1999 коп.
    r2 = client.post(
        "/api/receipts",
        json={"date": "2025-12-08", "product_id": 1, "qty": 1, "unit_cost": 19.99},
    )
    assert r1.status_code == 201 and r2.status_code == 201

    # Сначала списываем остаток 1 шт из партии id=2 (1000 ₽) с нулевой ценой продажи и расходами 50 ₽.
    s_zero = client.post(
        "/api/sales",
        json={
            "date": "2025-12-08",
            "marketplace": "Ozon",
            "product_id": 1,
            "qty": 1,
            "unit_price": 0.0,
            "commission": 30.0,
            "logistics": 20.0,
            "ads": 0.0,
        },
    )
    assert s_zero.status_code == 201

    # Теперь списываем обе дробные партии (100.13 + 19.99 = 120.12 ₽) по цене 19.99 ₽/шт.
    s_frac = client.post(
        "/api/sales",
        json={
            "date": "2025-12-09",
            "marketplace": "WB",
            "product_id": 1,
            "qty": 2,
            "unit_price": 19.99,
            "commission": 0.0,
            "logistics": 0.0,
            "ads": 0.0,
        },
    )
    assert s_frac.status_code == 201

    data = client.get("/api/dashboard").json()
    sales = {s["id"]: s for s in data["sales"]}

    zero_sale = sales[s_zero.json()["id"]]
    assert zero_sale["revenue"] == 0.0
    assert zero_sale["cogs"] == 1000.0
    assert zero_sale["total_expenses"] == 50.0
    assert zero_sale["profit"] == -1050.0
    assert zero_sale["margin_pct"] == 0.0

    frac_sale = sales[s_frac.json()["id"]]
    assert frac_sale["revenue"] == 39.98
    assert frac_sale["cogs"] == 120.12
    assert frac_sale["profit"] == -80.14
    assert frac_sale["fifo_allocations"] == [
        {
            "receipt_id": r1.json()["id"],
            "receipt_date": "2025-12-08",
            "qty": 1,
            "unit_cost": 100.13,
            "total_cost": 100.13,
        },
        {
            "receipt_id": r2.json()["id"],
            "receipt_date": "2025-12-08",
            "qty": 1,
            "unit_cost": 19.99,
            "total_cost": 19.99,
        },
    ]

    _assert_financial_invariants(data)


def test_targeted_fifo_recalculation_leaves_other_products_untouched(
    client: TestClient,
) -> None:
    """Точечный пересчёт FIFO по product_id=1 не затрагивает списания товара id=2."""
    from app.db import get_connection

    with get_connection() as conn:
        before_ids = [
            int(row["id"])
            for row in conn.execute(
                """
                SELECT fa.id
                FROM fifo_allocations fa
                INNER JOIN sales s ON s.id = fa.sale_id
                WHERE s.product_id = 2
                ORDER BY fa.id ASC
                """
            ).fetchall()
        ]

    resp = client.post(
        "/api/receipts",
        json={"date": "2025-12-08", "product_id": 1, "qty": 1, "unit_cost": 900.0},
    )
    assert resp.status_code == 201

    with get_connection() as conn:
        after_ids = [
            int(row["id"])
            for row in conn.execute(
                """
                SELECT fa.id
                FROM fifo_allocations fa
                INNER JOIN sales s ON s.id = fa.sale_id
                WHERE s.product_id = 2
                ORDER BY fa.id ASC
                """
            ).fetchall()
        ]

    assert after_ids == before_ids
