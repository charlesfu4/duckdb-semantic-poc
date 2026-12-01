SELECT
  metric_time__month
  , trip__fleet
  , SUM(__base_fare) AS base_fare
  , SUM(__trips) AS trips
FROM (
  SELECT
    DATE_TRUNC('month', picked_at) AS metric_time__month
    , fleet AS trip__fleet
    , CASE WHEN trip_id IS NOT NULL THEN 1 ELSE 0 END AS __trips
    , base_fare AS __base_fare
  FROM "warehouse"."main"."fct_trips" trips_src_10000
) subq_3
GROUP BY
  metric_time__month
  , trip__fleet
