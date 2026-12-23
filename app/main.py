"""FastAPI-приложение EXPIM Management Analytics."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date as dt_date
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query, status
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

from app.analytics import build_dashboard, get_products
from app.db import get_connection, init_db, reset_db, transaction
from app.fifo import InsufficientStockError, recalculate_fifo, rubles_to_kopeks
from app.schemas import ReceiptCreate, SaleCreate

PROJECT_ROOT = Path(__file__).resolve().parent.parent
INDEX_HTML_PATH = PROJECT_ROOT / "app" / "static" / "index.html"


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Инициализирует БД и пересчитывает FIFO при запуске приложения."""
    init_db()
    yield


app = FastAPI(
    title="EXPIM Management Analytics",
    version="1.0.0",
    lifespan=lifespan,
)


@app.exception_handler(InsufficientStockError)
async def insufficient_stock_handler(
    _, exc: InsufficientStockError
) -> JSONResponse:
    """Преобразует нехватку остатка FIFO в HTTP 400 с понятным сообщением."""
    return JSONResponse(
        status_code=status.HTTP_400_BAD_REQUEST,
        content={"detail": str(exc)},
    )


@app.get("/", response_model=None)
def serve_index() -> FileResponse | HTMLResponse:
    """Отдаёт одностраничный дашборд app/static/index.html."""
    if INDEX_HTML_PATH.exists():
        return FileResponse(INDEX_HTML_PATH, media_type="text/html; charset=utf-8")
    return HTMLResponse(
        content=(
            "<!doctype html><html lang='ru'><head><meta charset='utf-8'>"
            "<title>EXPIM Management Analytics</title></head>"
            "<body><h1>EXPIM Management Analytics API</h1>"
            "<p>Файл <code>app/static/index.html</code> пока не создан. "
            "Документация API: <a href='/docs'>/docs</a></p></body></html>"
        ),
        status_code=status.HTTP_200_OK,
    )


@app.get("/api/health")
def health_check() -> dict[str, str]:
    """Проверка работоспособности сервиса."""
    return {"status": "ok"}


@app.get("/api/products")
def api_products() -> list[dict[str, Any]]:
    """Возвращает справочник товаров."""
    with get_connection() as conn:
        return get_products(conn)


@app.get("/api/dashboard")
def api_dashboard(
    date_from: dt_date | None = Query(default=None),
    date_to: dt_date | None = Query(default=None),
    marketplace: Literal["Ozon", "WB"] | None = Query(default=None),
    product_id: int | None = Query(default=None, gt=0),
) -> dict[str, Any]:
    """Возвращает полную управленческую аналитику и остатки FIFO."""
    with get_connection() as conn:
        return build_dashboard(
            conn,
            date_from=date_from.isoformat() if date_from else None,
            date_to=date_to.isoformat() if date_to else None,
            marketplace=marketplace,
            product_id=product_id,
        )


def _ensure_product_exists(conn: Any, product_id: int) -> None:
    """Проверяет наличие товара в справочнике или выбрасывает HTTP 404."""
    exists = conn.execute(
        "SELECT 1 FROM products WHERE id = ?",
        (product_id,),
    ).fetchone()
    if exists is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Товар с id={product_id} не найден.",
        )


@app.post("/api/receipts", status_code=status.HTTP_201_CREATED)
def api_create_receipt(payload: ReceiptCreate) -> dict[str, Any]:
    """Добавляет поступление товара и атомарно пересчитывает FIFO."""
    with transaction() as conn:
        _ensure_product_exists(conn, payload.product_id)

        cursor = conn.execute(
            """
            INSERT INTO receipts (date, product_id, qty, unit_cost_kopeks)
            VALUES (?, ?, ?, ?)
            """,
            (
                payload.date.isoformat(),
                payload.product_id,
                payload.qty,
                rubles_to_kopeks(payload.unit_cost),
            ),
        )
        new_id = int(cursor.lastrowid)
        recalculate_fifo(conn, product_id=payload.product_id)

    return {"id": new_id, "status": "ok"}


@app.post("/api/sales", status_code=status.HTTP_201_CREATED)
def api_create_sale(payload: SaleCreate) -> dict[str, Any]:
    """Добавляет продажу с расходами и атомарно пересчитывает FIFO."""
    with transaction() as conn:
        _ensure_product_exists(conn, payload.product_id)

        cursor = conn.execute(
            """
            INSERT INTO sales (date, marketplace, product_id, qty, unit_price_kopeks)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                payload.date.isoformat(),
                payload.marketplace,
                payload.product_id,
                payload.qty,
                rubles_to_kopeks(payload.unit_price),
            ),
        )
        sale_id = int(cursor.lastrowid)

        conn.execute(
            """
            INSERT INTO expenses (sale_id, commission_kopeks, logistics_kopeks, ads_kopeks)
            VALUES (?, ?, ?, ?)
            """,
            (
                sale_id,
                rubles_to_kopeks(payload.commission),
                rubles_to_kopeks(payload.logistics),
                rubles_to_kopeks(payload.ads),
            ),
        )

        # Если остатка недостаточно (на дату продажи или для более поздних продаж),
        # recalculate_fifo выбросит InsufficientStockError и транзакция откатится.
        recalculate_fifo(conn, product_id=payload.product_id)

    return {"id": sale_id, "status": "ok"}


@app.post("/api/reset")
def api_reset() -> dict[str, str]:
    """Сбрасывает базу данных к эталонным тестовым данным."""
    reset_db()
    return {"status": "reset"}
