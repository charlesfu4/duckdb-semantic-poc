WITH sma_10006_cte AS (
  SELECT
    DATE_TRUNC('day', sold_at) AS metric_time__day
    , item_id AS item
    , net_paid AS __store_net_paid
    , net_profit AS __store_net_profit
    , ticket_number AS __store_baskets
  FROM "warehouse"."main"."fct_store_sales" store_sales_src_10000
)

, rss_10004_cte AS (
  SELECT
    valid_from AS valid_from__day
    , valid_to AS valid_to__day
    , category
    , item_id AS item
  FROM "warehouse"."main"."dim_item_history" item_history_src_10000
)

SELECT
  COALESCE(subq_9.metric_time__fiscal_year, subq_18.metric_time__fiscal_year) AS metric_time__fiscal_year
  , COALESCE(subq_9.item__category, subq_18.item__category) AS item__category
  , MAX(subq_9.store_net_paid) AS store_net_paid
  , MAX(subq_9.store_baskets) AS store_baskets
  , MAX(CAST(subq_18.store_net_profit AS DOUBLE) / CAST(NULLIF(subq_18.store_net_paid, 0) AS DOUBLE)) AS store_margin
FROM (
  SELECT
    subq_4.fiscal_year AS metric_time__fiscal_year
    , rss_10004_cte.category AS item__category
    , SUM(sma_10006_cte.__store_net_paid) AS store_net_paid
    , COUNT(DISTINCT sma_10006_cte.__store_baskets) AS store_baskets
  FROM sma_10006_cte
  LEFT OUTER JOIN
    rss_10004_cte
  ON
    (
      sma_10006_cte.item = rss_10004_cte.item
    ) AND (
      (
        sma_10006_cte.metric_time__day >= rss_10004_cte.valid_from__day
      ) AND (
        (
          sma_10006_cte.metric_time__day < rss_10004_cte.valid_to__day
        ) OR (
          rss_10004_cte.valid_to__day IS NULL
        )
      )
    )
  LEFT OUTER JOIN
    "warehouse"."main"."time_spine" subq_4
  ON
    sma_10006_cte.metric_time__day = subq_4.date_day
  GROUP BY
    subq_4.fiscal_year
    , rss_10004_cte.category
) subq_9
FULL OUTER JOIN (
  SELECT
    subq_13.fiscal_year AS metric_time__fiscal_year
    , rss_10004_cte.category AS item__category
    , SUM(sma_10006_cte.__store_net_profit) AS store_net_profit
    , SUM(sma_10006_cte.__store_net_paid) AS store_net_paid
  FROM sma_10006_cte
  LEFT OUTER JOIN
    rss_10004_cte
  ON
    (
      sma_10006_cte.item = rss_10004_cte.item
    ) AND (
      (
        sma_10006_cte.metric_time__day >= rss_10004_cte.valid_from__day
      ) AND (
        (
          sma_10006_cte.metric_time__day < rss_10004_cte.valid_to__day
        ) OR (
          rss_10004_cte.valid_to__day IS NULL
        )
      )
    )
  LEFT OUTER JOIN
    "warehouse"."main"."time_spine" subq_13
  ON
    sma_10006_cte.metric_time__day = subq_13.date_day
  GROUP BY
    subq_13.fiscal_year
    , rss_10004_cte.category
) subq_18
ON
  (
    subq_9.item__category = subq_18.item__category
  ) AND (
    subq_9.metric_time__fiscal_year = subq_18.metric_time__fiscal_year
  )
GROUP BY
  COALESCE(subq_9.metric_time__fiscal_year, subq_18.metric_time__fiscal_year)
  , COALESCE(subq_9.item__category, subq_18.item__category)
