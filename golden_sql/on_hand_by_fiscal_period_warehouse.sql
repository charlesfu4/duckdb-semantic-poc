SELECT
  subq_6.metric_time__fiscal_period AS metric_time__fiscal_period
  , subq_6.warehouse__state AS warehouse__state
  , SUM(subq_6.__units_on_hand) AS units_on_hand
FROM (
  SELECT
    subq_4.fiscal_period AS metric_time__fiscal_period
    , DATE_TRUNC('day', inventory_src_10000.snapshot_at) AS snapshot_at__day
    , warehouse_src_10000.state AS warehouse__state
    , inventory_src_10000.quantity_on_hand AS __units_on_hand
  FROM "warehouse"."main"."fct_inventory" inventory_src_10000
  LEFT OUTER JOIN
    "warehouse"."main"."dim_warehouse" warehouse_src_10000
  ON
    inventory_src_10000.warehouse_sk = warehouse_src_10000.warehouse_sk
  LEFT OUTER JOIN
    "warehouse"."main"."time_spine" subq_4
  ON
    DATE_TRUNC('day', inventory_src_10000.snapshot_at) = subq_4.date_day
) subq_6
INNER JOIN (
  SELECT
    subq_4.fiscal_period AS metric_time__fiscal_period
    , MAX(DATE_TRUNC('day', inventory_src_10000.snapshot_at)) AS snapshot_at__day__complete
  FROM "warehouse"."main"."fct_inventory" inventory_src_10000
  LEFT OUTER JOIN
    "warehouse"."main"."dim_warehouse" warehouse_src_10000
  ON
    inventory_src_10000.warehouse_sk = warehouse_src_10000.warehouse_sk
  LEFT OUTER JOIN
    "warehouse"."main"."time_spine" subq_4
  ON
    DATE_TRUNC('day', inventory_src_10000.snapshot_at) = subq_4.date_day
  GROUP BY
    subq_4.fiscal_period
) subq_8
ON
  subq_6.snapshot_at__day = subq_8.snapshot_at__day__complete
GROUP BY
  subq_6.metric_time__fiscal_period
  , subq_6.warehouse__state
