WITH rss_10005_cte AS (
  SELECT
    state
    , store_sk AS store
  FROM "warehouse"."main"."dim_store" store_src_10000
)

, cm_5_cte AS (
  SELECT
    DATE_TRUNC('year', store_sales_src_10000.sold_at) AS metric_time__year
    , rss_10005_cte.state AS store__state
    , SUM(store_sales_src_10000.net_paid) AS store_net_paid
  FROM "warehouse"."main"."fct_store_sales" store_sales_src_10000
  LEFT OUTER JOIN
    rss_10005_cte
  ON
    store_sales_src_10000.store_sk = rss_10005_cte.store
  GROUP BY
    DATE_TRUNC('year', store_sales_src_10000.sold_at)
    , rss_10005_cte.state
)

, rss_10006_cte AS (
  SELECT
    return_amt AS __store_return_amt
    , return_amt AS __store_return_amt_by_sale_date
    , DATE_TRUNC('year', returned_at) AS returned_at__year
    , DATE_TRUNC('year', sold_at) AS sold_at__year
    , store_sk AS store
  FROM "warehouse"."main"."fct_store_returns" store_returns_src_10000
)

, cm_6_cte AS (
  SELECT
    rss_10006_cte.returned_at__year AS metric_time__year
    , rss_10005_cte.state AS store__state
    , SUM(rss_10006_cte.__store_return_amt) AS store_return_amt
  FROM rss_10006_cte
  LEFT OUTER JOIN
    rss_10005_cte
  ON
    rss_10006_cte.store = rss_10005_cte.store
  GROUP BY
    rss_10006_cte.returned_at__year
    , rss_10005_cte.state
)

SELECT
  COALESCE(cm_5_cte.metric_time__year, cm_6_cte.metric_time__year, subq_20.metric_time__year, subq_32.metric_time__year) AS metric_time__year
  , COALESCE(cm_5_cte.store__state, cm_6_cte.store__state, subq_20.store__state, subq_32.store__state) AS store__state
  , MAX(cm_5_cte.store_net_paid) AS store_net_paid
  , MAX(cm_6_cte.store_return_amt) AS store_return_amt
  , MAX(CAST(subq_20.store_return_amt AS DOUBLE) / CAST(NULLIF(subq_20.store_net_paid, 0) AS DOUBLE)) AS store_return_rate
  , MAX(CAST(subq_32.store_return_amt_by_sale_date AS DOUBLE) / CAST(NULLIF(subq_32.store_net_paid, 0) AS DOUBLE)) AS store_return_rate_cohort
FROM cm_5_cte
FULL OUTER JOIN
  cm_6_cte
ON
  (
    cm_5_cte.store__state = cm_6_cte.store__state
  ) AND (
    cm_5_cte.metric_time__year = cm_6_cte.metric_time__year
  )
FULL OUTER JOIN (
  SELECT
    COALESCE(cm_6_cte.metric_time__year, cm_5_cte.metric_time__year) AS metric_time__year
    , COALESCE(cm_6_cte.store__state, cm_5_cte.store__state) AS store__state
    , MAX(cm_6_cte.store_return_amt) AS store_return_amt
    , MAX(cm_5_cte.store_net_paid) AS store_net_paid
  FROM cm_6_cte
  FULL OUTER JOIN
    cm_5_cte
  ON
    (
      cm_6_cte.store__state = cm_5_cte.store__state
    ) AND (
      cm_6_cte.metric_time__year = cm_5_cte.metric_time__year
    )
  GROUP BY
    COALESCE(cm_6_cte.metric_time__year, cm_5_cte.metric_time__year)
    , COALESCE(cm_6_cte.store__state, cm_5_cte.store__state)
) subq_20
ON
  (
    COALESCE(cm_5_cte.store__state, cm_6_cte.store__state) = subq_20.store__state
  ) AND (
    COALESCE(cm_5_cte.metric_time__year, cm_6_cte.metric_time__year) = subq_20.metric_time__year
  )
FULL OUTER JOIN (
  SELECT
    COALESCE(subq_30.metric_time__year, cm_5_cte.metric_time__year) AS metric_time__year
    , COALESCE(subq_30.store__state, cm_5_cte.store__state) AS store__state
    , MAX(subq_30.store_return_amt_by_sale_date) AS store_return_amt_by_sale_date
    , MAX(cm_5_cte.store_net_paid) AS store_net_paid
  FROM (
    SELECT
      rss_10006_cte.sold_at__year AS metric_time__year
      , rss_10005_cte.state AS store__state
      , SUM(rss_10006_cte.__store_return_amt_by_sale_date) AS store_return_amt_by_sale_date
    FROM rss_10006_cte
    LEFT OUTER JOIN
      rss_10005_cte
    ON
      rss_10006_cte.store = rss_10005_cte.store
    GROUP BY
      rss_10006_cte.sold_at__year
      , rss_10005_cte.state
  ) subq_30
  FULL OUTER JOIN
    cm_5_cte
  ON
    (
      subq_30.store__state = cm_5_cte.store__state
    ) AND (
      subq_30.metric_time__year = cm_5_cte.metric_time__year
    )
  GROUP BY
    COALESCE(subq_30.metric_time__year, cm_5_cte.metric_time__year)
    , COALESCE(subq_30.store__state, cm_5_cte.store__state)
) subq_32
ON
  (
    COALESCE(cm_5_cte.store__state, cm_6_cte.store__state, subq_20.store__state) = subq_32.store__state
  ) AND (
    COALESCE(cm_5_cte.metric_time__year, cm_6_cte.metric_time__year, subq_20.metric_time__year) = subq_32.metric_time__year
  )
GROUP BY
  COALESCE(cm_5_cte.metric_time__year, cm_6_cte.metric_time__year, subq_20.metric_time__year, subq_32.metric_time__year)
  , COALESCE(cm_5_cte.store__state, cm_6_cte.store__state, subq_20.store__state, subq_32.store__state)
