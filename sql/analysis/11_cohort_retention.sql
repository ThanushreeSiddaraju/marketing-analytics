-- Monthly retention by signup cohort.
-- A customer's cohort is the month of their first invoice. For each cohort and each
-- month after it, how many are still paying, and how much revenue they bring compared
-- with their first month. Only months that have actually happened are included, so
-- later cohorts have shorter rows.
WITH first_order AS (
    SELECT user_id, DATE_TRUNC('month', MIN(order_date)) AS cohort_month
    FROM fact_orders GROUP BY user_id
), activity AS (
    SELECT f.cohort_month,
           DATEDIFF('month', f.cohort_month, DATE_TRUNC('month', o.order_date)) AS months_since_first,
           o.user_id, o.revenue
    FROM fact_orders o JOIN first_order f USING (user_id)
), cells AS (
    SELECT cohort_month, months_since_first,
           COUNT(DISTINCT user_id) AS active_customers,
           SUM(revenue)            AS revenue
    FROM activity GROUP BY ALL
), sizes AS (
    SELECT cohort_month, active_customers AS cohort_size, revenue AS first_month_revenue
    FROM cells WHERE months_since_first = 0
), last_month AS (
    SELECT MAX(DATE_TRUNC('month', order_date)) AS m FROM fact_orders
), grid AS (
    -- every month each cohort could have been seen, including ones where nobody paid
    SELECT s.cohort_month, k.months_since_first
    FROM sizes s, range(0, 12) k(months_since_first), last_month l
    WHERE s.cohort_month + INTERVAL (k.months_since_first) MONTH <= l.m
)
SELECT
    STRFTIME(g.cohort_month, '%Y-%m')                            AS cohort,
    g.months_since_first,
    s.cohort_size,
    COALESCE(c.active_customers, 0)                              AS active_customers,
    ROUND(COALESCE(c.active_customers, 0) / s.cohort_size, 4)    AS retention,
    COALESCE(c.revenue, 0)                                       AS revenue,
    ROUND(COALESCE(c.revenue, 0) / s.first_month_revenue, 4)     AS revenue_retention
FROM grid g
JOIN sizes s USING (cohort_month)
LEFT JOIN cells c USING (cohort_month, months_since_first)
ORDER BY g.cohort_month, g.months_since_first;
