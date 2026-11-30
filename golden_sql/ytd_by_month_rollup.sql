SELECT
  metric_time__month
  , store_net_paid_ytd_rollup
FROM (
  SELECT
    metric_time__month
    , FIRST_VALUE(store_net_paid_ytd_rollup) OVER (
      PARTITION BY metric_time__month
      ORDER BY metric_time__day
      ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING
    ) AS store_net_paid_ytd_rollup
  FROM (
    SELECT
      subq_3.date_day AS metric_time__day
      , DATE_TRUNC('month', subq_3.date_day) AS metric_time__month
      , SUM(store_sales_daily_src_10000.net_paid) AS store_net_paid_ytd_rollup
    FROM "warehouse"."main"."time_spine" subq_3
    INNER JOIN
      "warehouse"."main"."fct_store_sales_daily" store_sales_daily_src_10000
    ON
      (
        DATE_TRUNC('day', store_sales_daily_src_10000.sold_on) <= subq_3.date_day
      ) AND (
        DATE_TRUNC('day', store_sales_daily_src_10000.sold_on) >= DATE_TRUNC('year', subq_3.date_day)
      )
    GROUP BY
      subq_3.date_day
      , DATE_TRUNC('month', subq_3.date_day)
  ) subq_9
) subq_10
GROUP BY
  metric_time__month
  , store_net_paid_ytd_rollup
