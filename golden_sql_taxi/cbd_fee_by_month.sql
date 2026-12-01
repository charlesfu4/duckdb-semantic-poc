WITH cm_5_cte AS (
  SELECT
    metric_time__month
    , SUM(__cbd_fee_total) AS cbd_fee_total
    , SUM(__trips) AS trips
  FROM (
    SELECT
      DATE_TRUNC('month', picked_at) AS metric_time__month
      , CASE WHEN trip_id IS NOT NULL THEN 1 ELSE 0 END AS __trips
      , cbd_fee AS __cbd_fee_total
    FROM "warehouse"."main"."fct_trips" trips_src_10000
  ) subq_3
  GROUP BY
    metric_time__month
)

SELECT
  COALESCE(subq_6.metric_time__month, subq_7.metric_time__month) AS metric_time__month
  , MAX(subq_6.cbd_fee_per_trip) AS cbd_fee_per_trip
  , MAX(subq_7.cbd_fee_total) AS cbd_fee_total
  , MAX(subq_7.trips) AS trips
FROM (
  SELECT
    metric_time__month
    , CAST(cbd_fee_total AS DOUBLE) / CAST(NULLIF(trips, 0) AS DOUBLE) AS cbd_fee_per_trip
  FROM cm_5_cte
) subq_6
FULL OUTER JOIN (
  SELECT
    metric_time__month
    , cbd_fee_total
    , trips
  FROM cm_5_cte
) subq_7
ON
  subq_6.metric_time__month = subq_7.metric_time__month
GROUP BY
  COALESCE(subq_6.metric_time__month, subq_7.metric_time__month)
