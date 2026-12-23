"""Работа с SQLite: схема, транзакции, начальное заполнение (seed) и сброс БД."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import os
from pathlib import Path
import sqlite3

from app.fifo import recalculate_fifo

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "analytics.db"

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sku TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    ozon_id TEXT,
    wb_id TEXT
);

CREATE TABLE IF NOT EXISTS receipts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    product_id INTEGER NOT NULL,
    qty INTEGER NOT NULL CHECK (qty > 0),
    unit_cost_kopeks INTEGER NOT NULL CHECK (unit_cost_kopeks >= 0),
    FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS sales (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    marketplace TEXT NOT NULL CHECK (marketplace IN ('Ozon', 'WB')),
    product_id INTEGER NOT NULL,
    qty INTEGER NOT NULL CHECK (qty > 0),
    unit_price_kopeks INTEGER NOT NULL CHECK (unit_price_kopeks >= 0),
    FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS expenses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sale_id INTEGER NOT NULL UNIQUE,
    commission_kopeks INTEGER NOT NULL DEFAULT 0 CHECK (commission_kopeks >= 0),
    logistics_kopeks INTEGER NOT NULL DEFAULT 0 CHECK (logistics_kopeks >= 0),
    ads_kopeks INTEGER NOT NULL DEFAULT 0 CHECK (ads_kopeks >= 0),
    FOREIGN KEY (sale_id) REFERENCES sales(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS fifo_allocations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sale_id INTEGER NOT NULL,
    receipt_id INTEGER NOT NULL,
    qty INTEGER NOT NULL CHECK (qty > 0),
    unit_cost_kopeks INTEGER NOT NULL CHECK (unit_cost_kopeks >= 0),
    total_cost_kopeks INTEGER NOT NULL CHECK (total_cost_kopeks >= 0),
    FOREIGN KEY (sale_id) REFERENCES sales(id) ON DELETE CASCADE,
    FOREIGN KEY (receipt_id) REFERENCES receipts(id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_receipts_product_date
    ON receipts(product_id, date, id);

CREATE INDEX IF NOT EXISTS idx_sales_product_date
    ON sales(product_id, date, id);

CREATE INDEX IF NOT EXISTS idx_sales_date_marketplace
    ON sales(date, marketplace);

CREATE INDEX IF NOT EXISTS idx_fifo_sale_id
    ON fifo_allocations(sale_id);

CREATE INDEX IF NOT EXISTS idx_fifo_receipt_id
    ON fifo_allocations(receipt_id);
"""

SEED_PRODUCTS = [
    (1, "PROD-A", "Товар А", "OZ-1001", "WB-2001"),
    (2, "PROD-B", "Товар Б", "OZ-1002", "WB-2002"),
]

SEED_RECEIPTS = [
    (1, "2025-12-01", 1, 1, 80000),
    (2, "2025-12-03", 1, 3, 100000),
    (3, "2025-12-04", 2, 5, 60000),
]

SEED_SALES = [
    (1, "2025-12-05", "Ozon", 1, 2, 150000),
    (2, "2025-12-06", "WB", 1, 1, 150000),
    (3, "2025-12-07", "Ozon", 2, 2, 120000),
]

SEED_EXPENSES = [
    (1, 1, 30000, 10000, 15000),
    (2, 2, 15000, 5000, 10000),
    (3, 3, 24000, 12000, 8000),
]


def get_db_path() -> Path:
    """Возвращает путь к файлу SQLite из env DB_PATH или путь по умолчанию."""
    raw = os.environ.get("DB_PATH")
    if raw:
        return Path(raw)
    return DEFAULT_DB_PATH


def connect() -> sqlite3.Connection:
    """Открывает соединение SQLite с внешними ключами и Row-фабрикой."""
    db_path = get_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    # isolation_level=None позволяет явно управлять BEGIN / COMMIT / ROLLBACK.
    conn = sqlite3.connect(str(db_path), isolation_level=None, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000;")
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


@contextmanager
def get_connection() -> Iterator[sqlite3.Connection]:
    """Контекст-менеджер для чтения данных."""
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def transaction() -> Iterator[sqlite3.Connection]:
    """Контекст-менеджер явной транзакции с автоматическим ROLLBACK при ошибке."""
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.execute("COMMIT")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def _create_schema(conn: sqlite3.Connection) -> None:
    for statement in SCHEMA_SQL.split(";"):
        stmt = statement.strip()
        if stmt:
            conn.execute(stmt)


def _insert_seed_data(conn: sqlite3.Connection) -> None:
    conn.executemany(
        """
        INSERT INTO products (id, sku, name, ozon_id, wb_id)
        VALUES (?, ?, ?, ?, ?)
        """,
        SEED_PRODUCTS,
    )
    conn.executemany(
        """
        INSERT INTO receipts (id, date, product_id, qty, unit_cost_kopeks)
        VALUES (?, ?, ?, ?, ?)
        """,
        SEED_RECEIPTS,
    )
    conn.executemany(
        """
        INSERT INTO sales (id, date, marketplace, product_id, qty, unit_price_kopeks)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        SEED_SALES,
    )
    conn.executemany(
        """
        INSERT INTO expenses (id, sale_id, commission_kopeks, logistics_kopeks, ads_kopeks)
        VALUES (?, ?, ?, ?, ?)
        """,
        SEED_EXPENSES,
    )


def init_db() -> None:
    """Создаёт схему, заполняет seed-данные (если БД пустая) и пересчитывает FIFO."""
    with transaction() as conn:
        _create_schema(conn)
        count = int(conn.execute("SELECT COUNT(*) FROM products").fetchone()[0])
        if count == 0:
            _insert_seed_data(conn)
        recalculate_fifo(conn)


def reset_db() -> None:
    """Сбрасывает БД к эталонным seed-данным и пересчитывает FIFO."""
    with transaction() as conn:
        _create_schema(conn)
        conn.execute("DELETE FROM fifo_allocations")
        conn.execute("DELETE FROM expenses")
        conn.execute("DELETE FROM sales")
        conn.execute("DELETE FROM receipts")
        conn.execute("DELETE FROM products")

        seq_exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sqlite_sequence'"
        ).fetchone()
        if seq_exists:
            conn.execute(
                """
                DELETE FROM sqlite_sequence
                WHERE name IN ('products', 'receipts', 'sales', 'expenses', 'fifo_allocations')
                """
            )

        _insert_seed_data(conn)
        recalculate_fifo(conn)
