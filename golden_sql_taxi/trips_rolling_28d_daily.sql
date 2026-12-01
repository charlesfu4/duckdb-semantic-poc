SELECT
  subq_3.date_day AS metric_time__day
  , SUM(trips_daily_src_10000.trips) AS trips_rolling_28d
FROM "warehouse"."main"."time_spine" subq_3
INNER JOIN
  "warehouse"."main"."fct_trips_daily" trips_daily_src_10000
ON
  (
    DATE_TRUNC('day', trips_daily_src_10000.picked_on) <= subq_3.date_day
  ) AND (
    DATE_TRUNC('day', trips_daily_src_10000.picked_on) > subq_3.date_day - INTERVAL 28 day
  )
GROUP BY
  subq_3.date_day
