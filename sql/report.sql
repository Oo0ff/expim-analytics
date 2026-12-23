-- Аналитический SQL-отчёт по продажам EXPIM Management Analytics.
-- Все денежные значения рассчитываются строго в целых копейках (*_kopeks).
--
-- Поддерживаемые опциональные параметры:
--   :date_from   (TEXT YYYY-MM-DD или NULL) — начало периода продаж (включительно)
--   :date_to     (TEXT YYYY-MM-DD или NULL) — конец периода продаж (включительно)
--   :marketplace (TEXT 'Ozon' | 'WB' или NULL) — фильтр по маркетплейсу
--   :product_id  (INTEGER или NULL) — фильтр по товару
--
-- Примечание по инвариантам FIFO:
--   Себестоимость берётся из заранее рассчитанной на полной истории таблицы
--   fifo_allocations, поэтому фильтрация по дате/площадке не искажает
--   историческую стоимость списанных партий.
--   Агрегация fifo_allocations вынесена в CTE sale_cogs, чтобы исключить
--   дублирование строк продаж и расходов при JOIN.

WITH sale_cogs AS (
    SELECT
        fa.sale_id,
        SUM(fa.total_cost_kopeks) AS cogs_kopeks
    FROM fifo_allocations fa
    GROUP BY fa.sale_id
),
sales_enriched AS (
    SELECT
        s.id AS sale_id,
        s.date,
        s.marketplace,
        s.product_id,
        p.sku,
        p.name AS product_name,
        s.qty,
        s.unit_price_kopeks,
        (s.qty * s.unit_price_kopeks) AS revenue_kopeks,
        COALESCE(sc.cogs_kopeks, 0) AS cogs_kopeks,
        COALESCE(e.commission_kopeks, 0) AS commission_kopeks,
        COALESCE(e.logistics_kopeks, 0) AS logistics_kopeks,
        COALESCE(e.ads_kopeks, 0) AS ads_kopeks,
        (
            COALESCE(e.commission_kopeks, 0)
            + COALESCE(e.logistics_kopeks, 0)
            + COALESCE(e.ads_kopeks, 0)
        ) AS total_expenses_kopeks
    FROM sales s
    INNER JOIN products p
        ON p.id = s.product_id
    LEFT JOIN sale_cogs sc
        ON sc.sale_id = s.id
    LEFT JOIN expenses e
        ON e.sale_id = s.id
    WHERE (:date_from IS NULL OR s.date >= :date_from)
      AND (:date_to IS NULL OR s.date <= :date_to)
      AND (:marketplace IS NULL OR s.marketplace = :marketplace)
      AND (:product_id IS NULL OR s.product_id = :product_id)
)
SELECT
    sale_id,
    date,
    marketplace,
    product_id,
    sku,
    product_name,
    qty,
    unit_price_kopeks,
    revenue_kopeks,
    cogs_kopeks,
    commission_kopeks,
    logistics_kopeks,
    ads_kopeks,
    total_expenses_kopeks,
    (revenue_kopeks - cogs_kopeks - total_expenses_kopeks) AS profit_kopeks
FROM sales_enriched
ORDER BY date ASC, sale_id ASC;
