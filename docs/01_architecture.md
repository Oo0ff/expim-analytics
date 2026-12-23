# Архитектура системы управленческой аналитики EXPIM (Задание №1)

Документ описывает целевую **production-архитектуру** внутренней системы управленческой аналитики для e-commerce бизнеса (Ozon + Wildberries) и её связь с рабочим прототипом в текущем репозитории.

---

## 1. Контекст и архитектурные принципы

Собственнику нужна одна достоверная картина бизнеса: реальная чистая прибыль по каждому товару и площадке с учётом FIFO-себестоимости, комиссий, логистики, рекламы и замороженных в остатках денег. Таблицы Excel и отчёты внутри кабинетов маркетплейсов расходятся по датам, идентификаторам и методикам расчёта.

Ключевые принципы архитектуры:

1. **Single Source of Truth (единый источник истины):** все отчёты, дашборд, алерты и AI-агенты читают данные исключительно из одного нормализованного учётного ядра.
2. **Разделение Raw/Staging и учётного ядра (Ledger):** сырые ответы API Ozon и Wildberries сохраняются неизменными в `raw_marketplace_events`. Бизнес-логика работает только с нормализованными сущностями (`sales`, `returns`, `financial_transactions`). Это позволяет переигрывать парсинг без повторных запросов к маркетплейсам и расследовать любое расхождение.
3. **Целочисленная денежная арифметика в копейках:** никаких `FLOAT`/`DOUBLE` в хранилище и расчётах. В прототипе SQLite используется `INTEGER` (`*_kopeks`); в production PostgreSQL — `BIGINT` (`*_kopeks`), чтобы исключить переполнение 32-битного int на суммарных оборотах свыше ~21,47 млн ₽. Округление до рублей выполняется только на границе представления.
4. **Воспроизводимый и аудируемый FIFO:** списания партий материализуются в таблице `fifo_allocations` с привязкой каждой продажи к конкретным `purchase_receipts`. Любая цифра себестоимости раскладывается до закупочной накладной (drill-down).
5. **Идемпотентность и детерминизм:** повторная доставка события от маркетплейса не создаёт дубль, а порядок списания FIFO всегда детерминирован ключом сортировки `(date ASC, id ASC)`.
6. **Модульный монолит с чёткими границами:** на старте нет избыточных микросервисов, но модули общаются через доменные контракты и Transactional Outbox, что позволяет выносить тяжёлые контуры по мере роста.

---

## 2. Архитектура системы

```mermaid
flowchart LR
    subgraph EXT["Внешние источники"]
        OZ["Ozon Seller API"]
        WB["Wildberries API"]
        MAN["Ручной ввод: закупки и доп. расходы"]
    end

    subgraph ING["Ingestion Layer"]
        SCHED["Планировщик и очередь задач"]
        CONN["Коннекторы Ozon / WB (rate-limit, retry)"]
        RAW["Сырое хранилище: raw_marketplace_events"]
        MAPQ["Очередь нераспознанных SKU"]
    end

    subgraph CORE["Core Domain (PostgreSQL)"]
        CAT["Каталог и маппинг внешних SKU"]
        FIFO["Складской и FIFO-движок"]
        LEDGER["Финансовый реестр и закрытие периодов"]
        OUTBOX["Transactional Outbox (доменные события)"]
    end

    subgraph READ["Read Layer и UI"]
        VIEWS["Предрасчитанные витрины и Materialized Views"]
        API["FastAPI Backend"]
        UI["Дашборд собственника"]
    end

    subgraph FUT["Будущие модули (Future Modules)"]
        FBO["Складской учёт FBO / FBS"]
        PROC["Модуль закупок и прогноза"]
        TG["Telegram-алерты и мониторинг"]
        AI["AI-агенты (read-only views / MCP-сервер)"]
    end

    OZ --> CONN
    WB --> CONN
    SCHED --> CONN
    CONN --> RAW
    RAW --> CAT
    CAT -->|"Не найден SKU"| MAPQ
    CAT --> FIFO
    MAN --> FIFO
    MAN --> LEDGER
    RAW --> LEDGER
    FIFO --> LEDGER
    FIFO --> OUTBOX
    LEDGER --> OUTBOX
    LEDGER --> VIEWS
    FIFO --> VIEWS
    VIEWS --> API
    API --> UI
    OUTBOX --> FBO
    OUTBOX --> PROC
    OUTBOX --> TG
    VIEWS -->|"analytics_ro"| AI
```

### Роль слоёв

| Слой | Ответственность | Гарантии |
|---|---|---|
| **Ingestion Layer** | Опрос API, соблюдение rate-limits, запись сырых JSONB-ответов, парсинг в доменные события | `at-least-once` доставка + идемпотентный `UPSERT`, полный аудит payload |
| **Core Domain** | Нормализованные товары, партии, продажи, возвраты, фин. операции, расчёт FIFO | ACID-транзакции, целочисленные копейки, ссылочная целостность |
| **Read Layer & UI** | Быстрые витрины, API дашборда, drill-down до партии | Время ответа `< 1–2 с`, отсутствие пересчёта FIFO на чтении |
| **Future Modules** | Подключаются через события outbox и read-only вьюхи | Нулевые правки ядра при добавлении новых сценариев |

---

## 3. Схема данных и взаимосвязи

### 3.1 ER-диаграмма

```mermaid
erDiagram
    products ||--o{ marketplace_listings : "маппится на площадки"
    products ||--o{ purchase_receipts : "закупается партиями"
    products ||--o{ sales : "продаётся"
    products ||--o{ financial_transactions : "несёт расходы по SKU"
    marketplace_listings ||--o{ sales : "идентифицирует карточку"
    sales ||--o{ returns : "может иметь возвраты"
    sales ||--o{ fifo_allocations : "списывает партии"
    purchase_receipts ||--o{ fifo_allocations : "расходуется в"
    sales ||--o{ financial_transactions : "связана с расходами"
    raw_marketplace_events ||--o{ sales : "источник синхронизации"
    raw_marketplace_events ||--o{ financial_transactions : "источник начислений"

    products {
        bigint id PK
        varchar sku UK
        varchar name
        boolean is_active
        timestamptz created_at
    }

    marketplace_listings {
        bigint id PK
        bigint product_id FK
        varchar marketplace
        varchar seller_account_id
        varchar external_sku
        varchar offer_id
        varchar nm_id
        varchar barcode
        boolean is_active
    }

    purchase_receipts {
        bigint id PK
        bigint product_id FK
        date receipt_date
        varchar supplier_name
        integer qty
        bigint unit_cost_kopeks
        bigint extra_delivery_kopeks
        bigint landed_unit_cost_kopeks
        timestamptz created_at
    }

    sales {
        bigint id PK
        bigint product_id FK
        bigint listing_id FK
        bigint source_event_id FK
        varchar marketplace
        varchar external_order_id
        varchar external_order_line_id
        date order_date
        date sale_date
        varchar status
        integer qty
        bigint unit_price_kopeks
        bigint seller_payout_price_kopeks
    }

    returns {
        bigint id PK
        bigint sale_id FK
        date return_date
        integer qty
        boolean is_restockable
        varchar reason
        bigint reverse_logistics_kopeks
    }

    financial_transactions {
        bigint id PK
        bigint sale_id FK
        bigint product_id FK
        bigint source_event_id FK
        varchar marketplace
        date operation_date
        varchar tx_type
        bigint amount_kopeks
        varchar external_tx_id
    }

    fifo_allocations {
        bigint id PK
        bigint sale_id FK
        bigint receipt_id FK
        integer qty
        bigint unit_cost_kopeks
        bigint total_cost_kopeks
    }

    raw_marketplace_events {
        bigint id PK
        varchar marketplace
        varchar event_type
        varchar external_event_id
        varchar idempotency_key
        integer version
        char payload_hash
        jsonb payload
        varchar processing_status
        timestamptz synced_at
    }
```

### 3.2 Production SQL DDL (PostgreSQL 14+)

```sql
-- 1. Канонический справочник внутренних товаров
CREATE TABLE products (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    sku         VARCHAR(64)  NOT NULL UNIQUE,
    name        VARCHAR(255) NOT NULL,
    category    VARCHAR(128),
    is_active   BOOLEAN      NOT NULL DEFAULT TRUE,
    created_at  TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at  TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

-- 2. Маппинг внутреннего SKU на идентификаторы Ozon и Wildberries
CREATE TABLE marketplace_listings (
    id                BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    product_id        BIGINT       NOT NULL REFERENCES products(id) ON DELETE RESTRICT,
    marketplace       VARCHAR(16)  NOT NULL CHECK (marketplace IN ('Ozon', 'WB')),
    seller_account_id VARCHAR(64)  NOT NULL,  -- ID кабинета/продавца для мультиаккаунтов
    external_sku      VARCHAR(128) NOT NULL,  -- канонический внешний ID карточки на площадке
    offer_id          VARCHAR(128),           -- Ozon offer_id / WB vendorCode
    nm_id             VARCHAR(64),            -- WB nmId / Ozon product_id
    barcode           VARCHAR(64),            -- EAN-13 / баркод партии
    is_active         BOOLEAN      NOT NULL DEFAULT TRUE,
    created_at        TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_marketplace_external_sku UNIQUE (marketplace, seller_account_id, external_sku)
);

CREATE INDEX idx_listings_product ON marketplace_listings (product_id);
CREATE INDEX idx_listings_barcode ON marketplace_listings (marketplace, seller_account_id, barcode) WHERE barcode IS NOT NULL;
CREATE INDEX idx_listings_offer   ON marketplace_listings (marketplace, seller_account_id, offer_id) WHERE offer_id IS NOT NULL;

-- 3. Сырые payload от API маркетплейсов (Staging / Append-only Audit Log с версионированием)
CREATE TABLE raw_marketplace_events (
    id                 BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    marketplace        VARCHAR(16)  NOT NULL CHECK (marketplace IN ('Ozon', 'WB')),
    event_type         VARCHAR(64)  NOT NULL, -- order, buyout, return, finance_report, stock
    external_event_id  VARCHAR(128) NOT NULL,
    idempotency_key    VARCHAR(255) NOT NULL, -- marketplace:event_type:external_event_id
    version            INTEGER      NOT NULL DEFAULT 1 CHECK (version >= 1),
    payload_hash       CHAR(64)     NOT NULL, -- SHA-256 от канонизированного JSON
    payload            JSONB        NOT NULL,
    processing_status  VARCHAR(24)  NOT NULL DEFAULT 'pending'
                       CHECK (processing_status IN ('pending', 'processed', 'unmapped_sku', 'failed')),
    error_message      TEXT,
    synced_at          TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    processed_at       TIMESTAMPTZ,
    CONSTRAINT uq_raw_event_version UNIQUE (idempotency_key, version)
);

CREATE INDEX idx_raw_events_status ON raw_marketplace_events (processing_status, synced_at);
CREATE INDEX idx_raw_events_lookup ON raw_marketplace_events (marketplace, event_type, external_event_id);
CREATE INDEX idx_raw_events_hash   ON raw_marketplace_events (idempotency_key, payload_hash);

-- 4. Партии закупок (основа расчёта FIFO)
CREATE TABLE purchase_receipts (
    id                     BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    product_id             BIGINT       NOT NULL REFERENCES products(id) ON DELETE RESTRICT,
    receipt_date           DATE         NOT NULL,
    supplier_name          VARCHAR(255),
    warehouse_code         VARCHAR(64)  NOT NULL DEFAULT 'MAIN',
    qty                    INTEGER      NOT NULL CHECK (qty > 0),
    unit_cost_kopeks       BIGINT       NOT NULL CHECK (unit_cost_kopeks >= 0),
    extra_delivery_kopeks  BIGINT       NOT NULL DEFAULT 0 CHECK (extra_delivery_kopeks >= 0),
    -- Эффективная себестоимость 1 шт с учётом доп. доставки на партию (landed cost).
    -- Округление остатка копеек распределяется на последнюю единицу в доменном сервисе.
    landed_unit_cost_kopeks BIGINT      NOT NULL CHECK (landed_unit_cost_kopeks >= 0),
    comment                TEXT,
    created_at             TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_receipts_fifo ON purchase_receipts (product_id, receipt_date ASC, id ASC);

-- 5. Продажи (нормализованный реестр заказов/выкупов)
CREATE TABLE sales (
    id                          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    product_id                  BIGINT       NOT NULL REFERENCES products(id) ON DELETE RESTRICT,
    listing_id                  BIGINT       REFERENCES marketplace_listings(id) ON DELETE RESTRICT,
    source_event_id             BIGINT       REFERENCES raw_marketplace_events(id) ON DELETE SET NULL,
    marketplace                 VARCHAR(16)  NOT NULL CHECK (marketplace IN ('Ozon', 'WB')),
    external_order_id           VARCHAR(128) NOT NULL,
    -- Уникальный ID позиции/отправления (например, posting_number или line_id),
    -- чтобы корректно учитывать частичные выкупы и разные отправления с одним SKU внутри заказа.
    external_order_line_id      VARCHAR(128) NOT NULL,
    order_date                  DATE         NOT NULL,
    sale_date                   DATE         NOT NULL, -- дата признания выручки для FIFO и P&L
    status                      VARCHAR(24)  NOT NULL DEFAULT 'completed'
                                CHECK (status IN ('ordered', 'completed', 'cancelled', 'returned')),
    qty                         INTEGER      NOT NULL CHECK (qty > 0),
    unit_price_kopeks           BIGINT       NOT NULL CHECK (unit_price_kopeks >= 0),
    -- Цена для расчёта выручки селлера (с учётом СПП / соинвеста площадки)
    seller_payout_price_kopeks  BIGINT       NOT NULL CHECK (seller_payout_price_kopeks >= 0),
    created_at                  TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at                  TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_sales_external_order_line UNIQUE (marketplace, external_order_id, external_order_line_id)
);

CREATE INDEX idx_sales_fifo   ON sales (product_id, sale_date ASC, id ASC);
CREATE INDEX idx_sales_report ON sales (sale_date, marketplace, product_id);

-- 6. Возвраты (с разделением годного остатка и брака)
CREATE TABLE returns (
    id                        BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    sale_id                   BIGINT      NOT NULL REFERENCES sales(id) ON DELETE RESTRICT,
    source_event_id           BIGINT      REFERENCES raw_marketplace_events(id) ON DELETE SET NULL,
    return_date               DATE        NOT NULL,
    qty                       INTEGER     NOT NULL CHECK (qty > 0),
    is_restockable            BOOLEAN     NOT NULL, -- TRUE: возврат в остаток; FALSE: списание в брак
    reason                    VARCHAR(255),
    reverse_logistics_kopeks  BIGINT      NOT NULL DEFAULT 0 CHECK (reverse_logistics_kopeks >= 0),
    created_at                TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_returns_sale ON returns (sale_id);
CREATE INDEX idx_returns_date ON returns (return_date);

-- 7. Финансовые транзакции и расходы (уровня продажи, товара или всей площадки)
CREATE TABLE financial_transactions (
    id               BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    sale_id          BIGINT       REFERENCES sales(id) ON DELETE RESTRICT,
    product_id       BIGINT       REFERENCES products(id) ON DELETE RESTRICT,
    source_event_id  BIGINT       REFERENCES raw_marketplace_events(id) ON DELETE SET NULL,
    marketplace      VARCHAR(16)  NOT NULL CHECK (marketplace IN ('Ozon', 'WB')),
    operation_date   DATE         NOT NULL,
    tx_type          VARCHAR(32)  NOT NULL CHECK (tx_type IN (
                         'commission', 'logistics', 'reverse_logistics',
                         'ads', 'storage', 'penalty', 'acceptance',
                         'acquiring', 'adjustment'
                     )),
    -- Положительное значение = расход; отрицательное = компенсация/сторнирование
    amount_kopeks    BIGINT       NOT NULL,
    external_tx_id   VARCHAR(128),
    description      TEXT,
    created_at       TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_fin_tx_external UNIQUE (marketplace, external_tx_id, tx_type)
);

CREATE INDEX idx_fin_tx_sale       ON financial_transactions (sale_id) WHERE sale_id IS NOT NULL;
CREATE INDEX idx_fin_tx_date_mp    ON financial_transactions (operation_date, marketplace, product_id);
CREATE INDEX idx_fin_tx_type_date  ON financial_transactions (tx_type, operation_date);

-- 8. Материализованные списания партий FIFO
CREATE TABLE fifo_allocations (
    id                 BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    sale_id            BIGINT  NOT NULL REFERENCES sales(id) ON DELETE CASCADE,
    receipt_id         BIGINT  NOT NULL REFERENCES purchase_receipts(id) ON DELETE RESTRICT,
    qty                INTEGER NOT NULL CHECK (qty > 0),
    unit_cost_kopeks   BIGINT  NOT NULL CHECK (unit_cost_kopeks >= 0),
    -- Не равно строго qty * unit_cost_kopeks, так как при распределении неделимого остатка
    -- копеек доп. доставки (landed cost) на последнюю единицу партии итоговая сумма строки
    -- может отличаться от произведения на несколько копеек. Точная сверка делается в сервисе.
    total_cost_kopeks  BIGINT  NOT NULL CHECK (total_cost_kopeks >= 0),
    created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_fifo_sale_receipt UNIQUE (sale_id, receipt_id)
);

CREATE INDEX idx_fifo_sale    ON fifo_allocations (sale_id);
CREATE INDEX idx_fifo_receipt ON fifo_allocations (receipt_id);
```

> **Примечание по расширяемости схемы:** для работы production-контуров добавляются вспомогательные инфраструктурные таблицы `outbox_events` (события для будущих модулей), `period_locks` (дата закрытого месяца) и `sync_watermarks` (курсоры и последние успешные даты синка по каждому эндпоинту). Они не меняют доменное ядро.

---

## 4. Как связаны поступления, товары, продажи и финансы

Поток учёта строится как прозрачная бухгалтерская цепочка:

1. **Каталог (`products` + `marketplace_listings`):** объединяет разные карточки на Ozon и Wildberries под одним внутренним `product_id`. Все складские и финансовые расчёты ведутся по каноническому SKU.
2. **Приход (`purchase_receipts`):** формирует упорядоченные во времени партии с известной ценой закупки (в production — с капитализированными доп. расходами на доставку партии).
3. **Продажа (`sales`) и списание (`fifo_allocations`):** в момент проведения продажи FIFO-движок берёт доступные партии данного `product_id`, у которых `receipt_date <= sale_date` и остаток `> 0`, в строгом порядке `(receipt_date ASC, id ASC)`. Для каждого фрагмента создаётся строка `fifo_allocations` с фиксированными `unit_cost_kopeks` и `total_cost_kopeks`.
4. **Расходы (`financial_transactions`):** прямые расходы (комиссия, логистика, реклама на карточку) привязываются к `sale_id`. Непрямые (хранение, штрафы, бренд-реклама) могут иметь `sale_id = NULL` и привязываться к `product_id` или только к `marketplace` — так они честно попадают в P&L, не искажая себестоимость единицы.
5. **Возвраты (`returns`):** при `is_restockable = TRUE` товар возвращается в учётный остаток (восстановлением исходной FIFO-аллокации или созданием возвратной партии по цене списания); при `is_restockable = FALSE` фиксируется убыток/брак и обратная логистика без увеличения годного остатка.

### Пересчёт FIFO при корректировках задним числом

Если добавляется поступление или продажа с датой в прошлом:

1. В рамках одной ACID-транзакции определяется `min_affected_date` по конкретному `product_id`.
2. Если период **закрыт** (`min_affected_date <= period_lock_date`), исторические проводки не перезаписываются — создаётся сторнирующая/корректирующая запись в текущем открытом периоде.
3. Если период **открыт** (в прототипе — вся база), выполняется детерминированный пересчёт `fifo_allocations` по всем операциям товара в порядке `(date ASC, id ASC)`:
   - На каждой продаже проверяется условие `receipt_date <= sale_date` и достаточность суммарного остатка.
   - Если хотя бы одна продажа (новая или последующая) уходит в минус — вся транзакция откатывается (`ROLLBACK`) и возвращается ошибка `InsufficientStockError` с указанием товара, даты, запрошенного и доступного количества.
4. **Фильтрация отчёта не ломает FIFO:** `date_from` и `date_to` применяются только при выборке из уже рассчитанных `fifo_allocations` и расчёте остатков на дату `date_to`.

---

## 5. Интеграция с Ozon и Wildberries

Обе площадки имеют принципиально разные API-контракты и жизненный цикл данных:

| Аспект | Ozon Seller API | Wildberries API | Решение в архитектуре |
|---|---|---|---|
| **Идентификаторы товара** | `offer_id` (артикул продавца), `product_id`, `sku` (FBO/FBS) | `nmId` (артикул WB), `vendorCode`, `barcode` (размер/баркод) | Нормализация через `marketplace_listings` с индексами по `external_sku`, `offer_id`, `barcode` |
| **Пагинация** | Курсор/offset (`last_id` / `limit`), строгие окна дат | Курсор `rrdid` в отчётах реализации, лимиты строк на страницу | Хранение курсора и последней даты в `sync_watermarks` |
| **Rate-limits** | Лимиты на метод и Seller ID | Агрессивные лимиты (часто 1 req/min на тяжёлые отчёты) | Отдельный token-bucket limiter на каждый ключ/эндпоинт + экспоненциальный backoff на `429`/`5xx` |
| **Разрыв заказ ↔ финотчёт** | Постинг создаётся мгновенно, начисления и удержания приходят позже | Оперативный отчёт заказов vs еженедельный детальный отчёт реализации | Разные интервалы сбора; `sales` обновляется по статусу, `financial_transactions` догружаются по факту закрытия отчёта |

### Очередь нераспознанных SKU

Если API присылает продажу по новому `offer_id`/`nmId`/`barcode`, которого ещё нет в `marketplace_listings`:

- Сырой JSON **не теряется** — он сохраняется в `raw_marketplace_events` со статусом `unmapped_sku`.
- Запись попадает в очередь ручной привязки (менеджер связывает её с существующим `product_id` или создаёт новый товар).
- В Telegram отправляется алерт «Обнаружен нераспознанный SKU на Ozon/WB — N продаж ожидают маппинга».
- После привязки воркер переигрывает все события со статусом `unmapped_sku` автоматически и без дублей.

---

## 6. Подключение новых модулей без переработки ядра

1. **Transactional Outbox и доменные события:** в той же транзакции, что и запись бизнес-данных, пишется событие в `outbox_events`:
   - `stock.changed` — изменился остаток партии (подписчики: модуль закупок/прогноза, складской учёт FBO/FBS, алерт низкого остатка).
   - `sale.synced` — появилась или обновилась продажа (подписчики: Telegram-уведомления, пересчёт KPI-витрин).
   - `return.recorded` — зафиксирован возврат или брак (подписчики: отдел качества, контроль процента выкупа).
   - `fifo.recalculated` — пересчитана себестоимость периода (подписчики: инвалидация кэша витрин).
2. **Read-only витрины для AI-агентов (MCP / Text-to-SQL):** AI-агенты не получают доступа к таблицам ядра и прав на запись. Для них выделяется отдельная роль PostgreSQL (`analytics_ro`) и набор безопасных SQL VIEW (`v_daily_pnl`, `v_sku_unit_economics`, `v_current_stock_batches`) с таймаутом запроса (`statement_timeout = '5s'`).
3. **Изоляция контуров:** новый модуль (например, прогноз закупок на 30 дней) читает витрины и слушает события outbox, не меняя DDL таблиц `sales`, `purchase_receipts` и `fifo_allocations`.

---

## 7. Обоснование ключевых решений

| Решение | Выбранный вариант | Альтернатива | Почему выбрано именно так |
|---|---|---|---|
| **СУБД** | SQLite в прототипе, PostgreSQL в production | Сразу PostgreSQL или MongoDB | SQLite обеспечивает запуск прототипа за 30 секунд без Docker; строгий SQL и ACID упрощают миграцию в PostgreSQL для конкурентной записи, `JSONB`, партиций и `MATERIALIZED VIEW` |
| **Денежный тип** | `INTEGER` (SQLite) / `BIGINT` (PG) в копейках | `FLOAT` / `DECIMAL` | `FLOAT` даёт ошибки округления (`0.1 + 0.2 != 0.3`), что недопустимо в финучёте; целые копейки быстры, предсказуемы и не зависят от настроек float-сериализации |
| **Хранение FIFO** | Материализованная таблица `fifo_allocations` | Расчёт FIFO «на лету» при каждом `GET /dashboard` | Чтение отчётов мгновенное, возможен прозрачный drill-down до партии и простой аналитический SQL (`sql/report.sql`) без рекурсии и оконных хаков на лету |
| **Уровень расходов** | `financial_transactions` с nullable `sale_id` | Только поля внутри `sales` | В реальном e-commerce хранение, штрафы и бренд-реклама не привязаны к одному заказу; прототип упрощает это до `expenses`, привязанной к `sale_id`, но production-модель покрывает оба типа |

### Соответствие прототипа и целевого ядра

| Прототип (SQLite) | Production (PostgreSQL) | Комментарий |
|---|---|---|
| `products` (с полями `ozon_id`, `wb_id`) | `products` + `marketplace_listings` | Вынесено в отдельную таблицу для мультиаккаунтов, баркодов и нескольких карточек на SKU |
| `receipts` | `purchase_receipts` | Добавлены поставщик, склад и `landed_unit_cost_kopeks` |
| `sales` | `sales` | Добавлены `external_order_id`, статус, `seller_payout_price_kopeks` |
| `expenses` | `financial_transactions` | Расширено на непрямые расходы уровня SKU и площадки |
| `fifo_allocations` | `fifo_allocations` | Совпадает по смыслу и структуре на 100% |
