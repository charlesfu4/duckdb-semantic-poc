SELECT
  metric_time__month
  , store_net_paid + catalog_net_paid AS total_net_paid
FROM (
  SELECT
    COALESCE(subq_5.metric_time__month, subq_11.metric_time__month) AS metric_time__month
    , MAX(subq_5.store_net_paid) AS store_net_paid
    , MAX(subq_11.catalog_net_paid) AS catalog_net_paid
  FROM (
    SELECT
      DATE_TRUNC('month', sold_at) AS metric_time__month
      , SUM(net_paid) AS store_net_paid
    FROM "warehouse"."main"."fct_store_sales" store_sales_src_10000
    GROUP BY
      DATE_TRUNC('month', sold_at)
  ) subq_5
  FULL OUTER JOIN (
    SELECT
      DATE_TRUNC('month', sold_at) AS metric_time__month
      , SUM(net_paid) AS catalog_net_paid
    FROM "warehouse"."main"."fct_catalog_sales" catalog_sales_src_10000
    GROUP BY
      DATE_TRUNC('month', sold_at)
  ) subq_11
  ON
    subq_5.metric_time__month = subq_11.metric_time__month
  GROUP BY
    COALESCE(subq_5.metric_time__month, subq_11.metric_time__month)
) subq_12
