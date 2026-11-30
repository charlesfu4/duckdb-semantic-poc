WITH sma_10006_cte AS (
  SELECT
    DATE_TRUNC('day', sold_at) AS metric_time__day
    , DATE_TRUNC('month', sold_at) AS metric_time__month
    , net_paid AS __store_net_paid
    , customer_sk AS __store_customers
  FROM "warehouse"."main"."fct_store_sales" store_sales_src_10000
)

SELECT
  COALESCE(subq_5.metric_time__month, subq_16.metric_time__month) AS metric_time__month
  , MAX(subq_5.store_customers) AS store_customers
  , MAX(subq_16.store_net_paid_ytd) AS store_net_paid_ytd
FROM (
  SELECT
    metric_time__month
    , COUNT(DISTINCT __store_customers) AS store_customers
  FROM sma_10006_cte
  GROUP BY
    metric_time__month
) subq_5
FULL OUTER JOIN (
  SELECT
    metric_time__month
    , store_net_paid_ytd
  FROM (
    SELECT
      metric_time__month
      , FIRST_VALUE(store_net_paid_ytd) OVER (
        PARTITION BY metric_time__month
        ORDER BY metric_time__day
        ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING
      ) AS store_net_paid_ytd
    FROM (
      SELECT
        subq_8.date_day AS metric_time__day
        , DATE_TRUNC('month', subq_8.date_day) AS metric_time__month
        , SUM(sma_10006_cte.__store_net_paid) AS store_net_paid_ytd
      FROM "warehouse"."main"."time_spine" subq_8
      INNER JOIN
        sma_10006_cte
      ON
        (
          sma_10006_cte.metric_time__day <= subq_8.date_day
        ) AND (
          sma_10006_cte.metric_time__day >= DATE_TRUNC('year', subq_8.date_day)
        )
      GROUP BY
        subq_8.date_day
        , DATE_TRUNC('month', subq_8.date_day)
    ) subq_14
  ) subq_15
  GROUP BY
    metric_time__month
    , store_net_paid_ytd
) subq_16
ON
  subq_5.metric_time__month = subq_16.metric_time__month
GROUP BY
  COALESCE(subq_5.metric_time__month, subq_16.metric_time__month)
