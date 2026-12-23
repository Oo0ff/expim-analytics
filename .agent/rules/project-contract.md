---
trigger: always_on
---

# Контракт проекта EXPIM Management Analytics

## 1. Стек и запуск
- Backend: Python 3.12+, FastAPI, Uvicorn, чистый `sqlite3` (без SQLAlchemy), Pydantic v2.
- Frontend: один файл `app/static/index.html` (Tailwind CSS CDN + Chart.js CDN + Vanilla JS, без Node/npm).
- Тесты: `pytest` + `fastapi.testclient`.
- Запуск одной командой: `uvicorn app.main:app --reload --port 8000` (главная страница `/` отдаёт `app/static/index.html`).

## 2. Базовые тестовые данные (Seed)
Использовать даты декабря 2025 года (`2025-12-01` .. `2025-12-07`).

Товары (`products`):
1. `id=1`, `sku="PROD-A"`, `name="Товар А"`, `ozon_id="OZ-1001"`, `wb_id="WB-2001"`
2. `id=2`, `sku="PROD-B"`, `name="Товар Б"`, `ozon_id="OZ-1002"`, `wb_id="WB-2002"`

Поступления (`receipts`):
- `2025-12-01` | Товар А | 1 шт | 800 ₽ (80000 коп.)
- `2025-12-03` | Товар А | 3 шт | 1000 ₽ (100000 коп.)
- `2025-12-04` | Товар Б | 5 шт | 600 ₽ (60000 коп.)

Продажи (`sales`) + расходы (`expenses`, привязаны к `sale_id`):
- `2025-12-05` | `Ozon` | Товар А | 2 шт | 1500 ₽/шт | комиссия 300 ₽, логистика 100 ₽, реклама 150 ₽
- `2025-12-06` | `WB`   | Товар А | 1 шт | 1500 ₽/шт | комиссия 150 ₽, логистика 50 ₽, реклама 100 ₽
- `2025-12-07` | `Ozon` | Товар Б | 2 шт | 1200 ₽/шт | комиссия 240 ₽, логистика 120 ₽, реклама 80 ₽

## 3. Эталонные контрольные значения (для автотестов и проверки UI)
- Выручка: `6900.00 ₽`
- Себестоимость (FIFO): `4000.00 ₽` (Продажа 1: `1×800 + 1×1000 = 1800`, Продажа 2: `1×1000 = 1000`, Продажа 3: `2×600 = 1200`)
- Расходы: `1290.00 ₽` (Комиссия `690`, Логистика `270`, Реклама `330`)
- Чистая прибыль: `1610.00 ₽`
- Маржинальность: `23.33%` (`1610 / 6900 * 100`)
- Остатки: `4 шт` на сумму `2800.00 ₽` (Товар А: `1 шт × 1000 = 1000 ₽`; Товар Б: `3 шт × 600 = 1800 ₽`)

## 4. Строгий HTTP API-контракт (JSON)

### `GET /api/products`
Ответ:
```json
[
  {"id": 1, "sku": "PROD-A", "name": "Товар А", "ozon_id": "OZ-1001", "wb_id": "WB-2001"},
  {"id": 2, "sku": "PROD-B", "name": "Товар Б", "ozon_id": "OZ-1002", "wb_id": "WB-2002"}
]
```

### `GET /api/dashboard`

Query-параметры (все опциональные):

* `date_from` (`YYYY-MM-DD`)
* `date_to` (`YYYY-MM-DD`)
* `marketplace` (`Ozon` | `WB`)
* `product_id` (`int`)

Ответ (все суммы в рублях с точностью до 2 знаков, расчёты на бэкенде строго в копейках `int`):

```json
{
  "filters": {"date_from": null, "date_to": null, "marketplace": null, "product_id": null},
  "summary": {
    "revenue": 6900.0,
    "cogs": 4000.0,
    "expenses": 1290.0,
    "expenses_breakdown": {"commission": 690.0, "logistics": 270.0, "ads": 330.0},
    "profit": 1610.0,
    "margin_pct": 23.33,
    "inventory_qty": 4,
    "inventory_value": 2800.0
  },
  "by_product": [
    {
      "product_id": 1, "sku": "PROD-A", "product_name": "Товар А",
      "sold_qty": 3, "revenue": 4500.0, "cogs": 2800.0, "expenses": 850.0,
      "profit": 850.0, "margin_pct": 18.89,
      "stock_qty": 1, "stock_value": 1000.0
    }
  ],
  "by_marketplace": [
    {
      "marketplace": "Ozon", "orders_count": 2, "sold_qty": 4,
      "revenue": 5400.0, "cogs": 3000.0, "expenses": 990.0,
      "profit": 1410.0, "margin_pct": 26.11
    }
  ],
  "inventory_batches": [
    {
      "receipt_id": 2, "date": "2025-12-03", "product_id": 1, "product_name": "Товар А",
      "initial_qty": 3, "remaining_qty": 1, "unit_cost": 1000.0, "remaining_value": 1000.0
    }
  ],
  "receipts": [
    {
      "id": 1, "date": "2025-12-01", "product_id": 1, "product_name": "Товар А",
      "qty": 1, "unit_cost": 800.0, "total_cost": 800.0, "remaining_qty": 0
    }
  ],
  "sales": [
    {
      "id": 1, "date": "2025-12-05", "marketplace": "Ozon",
      "product_id": 1, "product_name": "Товар А",
      "qty": 2, "unit_price": 1500.0, "revenue": 3000.0,
      "cogs": 1800.0, "commission": 300.0, "logistics": 100.0, "ads": 150.0,
      "total_expenses": 550.0, "profit": 650.0, "margin_pct": 21.67,
      "fifo_allocations": [
        {"receipt_id": 1, "receipt_date": "2025-12-01", "qty": 1, "unit_cost": 800.0, "total_cost": 800.0},
        {"receipt_id": 2, "receipt_date": "2025-12-03", "qty": 1, "unit_cost": 1000.0, "total_cost": 1000.0}
      ]
    }
  ]
}
```

### `POST /api/receipts`

Тело запроса:

```json
{"date": "2025-12-08", "product_id": 1, "qty": 5, "unit_cost": 950.0}
```

Ответ `201 Created`: `{"id": 4, "status": "ok"}`.

### `POST /api/sales`

Тело запроса:

```json
{
  "date": "2025-12-08",
  "marketplace": "Ozon",
  "product_id": 1,
  "qty": 1,
  "unit_price": 1600.0,
  "commission": 160.0,
  "logistics": 80.0,
  "ads": 50.0
}
```

Ответ `201 Created`: `{"id": 4, "status": "ok"}`.
При нехватке остатка на дату продажи (или если добавление продажи задним числом ломает остаток последующих продаж): `400 Bad Request` с понятным полем `{"detail": "..."}`.

### `POST /api/reset`

Сбрасывает БД к исходным тестовым данным. Ответ `200 OK`: `{"status": "reset"}`.
