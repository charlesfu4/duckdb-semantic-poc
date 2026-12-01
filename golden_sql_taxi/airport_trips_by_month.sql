WITH sma_10001_cte AS (
  SELECT
    DATE_TRUNC('month', picked_at) AS metric_time__month
    , pu_zone_id AS pickup_zone
    , do_zone_id AS dropoff_zone
    , CASE WHEN trip_id IS NOT NULL THEN 1 ELSE 0 END AS __airport_pickups
    , CASE WHEN trip_id IS NOT NULL THEN 1 ELSE 0 END AS __airport_dropoffs
    , CASE WHEN trip_id IS NOT NULL THEN 1 ELSE 0 END AS __airport_trips
  FROM "warehouse"."main"."fct_trips" trips_src_10000
)

, rss_10004_cte AS (
  SELECT
    is_airport
    , pickup_zone_id AS pickup_zone
    , dropoff_zone_id AS dropoff_zone
  FROM "warehouse"."main"."dim_zone" zone_src_10000
)

SELECT
  COALESCE(subq_11.metric_time__month, subq_20.metric_time__month, subq_29.metric_time__month) AS metric_time__month
  , MAX(subq_11.airport_trips) AS airport_trips
  , MAX(subq_20.airport_pickups) AS airport_pickups
  , MAX(subq_29.airport_dropoffs) AS airport_dropoffs
FROM (
  SELECT
    metric_time__month
    , SUM(airport_trips) AS airport_trips
  FROM (
    SELECT
      subq_1.metric_time__month AS metric_time__month
      , subq_3.is_airport AS pickup_zone__is_airport
      , subq_5.is_airport AS dropoff_zone__is_airport
      , subq_1.__airport_trips AS airport_trips
    FROM (
      SELECT
        metric_time__month
        , pickup_zone
        , dropoff_zone
        , __airport_trips
      FROM sma_10001_cte
    ) subq_1
    LEFT OUTER JOIN (
      SELECT
        pickup_zone
        , is_airport
      FROM rss_10004_cte
    ) subq_3
    ON
      subq_1.pickup_zone = subq_3.pickup_zone
    LEFT OUTER JOIN (
      SELECT
        dropoff_zone
        , is_airport
      FROM rss_10004_cte
    ) subq_5
    ON
      subq_1.dropoff_zone = subq_5.dropoff_zone
  ) subq_7
  WHERE pickup_zone__is_airport = true or dropoff_zone__is_airport = true
  GROUP BY
    metric_time__month
) subq_11
FULL OUTER JOIN (
  SELECT
    metric_time__month
    , SUM(airport_pickups) AS airport_pickups
  FROM (
    SELECT
      sma_10001_cte.metric_time__month AS metric_time__month
      , rss_10004_cte.is_airport AS pickup_zone__is_airport
      , sma_10001_cte.__airport_pickups AS airport_pickups
    FROM sma_10001_cte
    LEFT OUTER JOIN
      rss_10004_cte
    ON
      sma_10001_cte.pickup_zone = rss_10004_cte.pickup_zone
  ) subq_16
  WHERE pickup_zone__is_airport = true
  GROUP BY
    metric_time__month
) subq_20
ON
  subq_11.metric_time__month = subq_20.metric_time__month
FULL OUTER JOIN (
  SELECT
    metric_time__month
    , SUM(airport_dropoffs) AS airport_dropoffs
  FROM (
    SELECT
      sma_10001_cte.metric_time__month AS metric_time__month
      , rss_10004_cte.is_airport AS dropoff_zone__is_airport
      , sma_10001_cte.__airport_dropoffs AS airport_dropoffs
    FROM sma_10001_cte
    LEFT OUTER JOIN
      rss_10004_cte
    ON
      sma_10001_cte.dropoff_zone = rss_10004_cte.dropoff_zone
  ) subq_25
  WHERE dropoff_zone__is_airport = true
  GROUP BY
    metric_time__month
) subq_29
ON
  COALESCE(subq_11.metric_time__month, subq_20.metric_time__month) = subq_29.metric_time__month
GROUP BY
  COALESCE(subq_11.metric_time__month, subq_20.metric_time__month, subq_29.metric_time__month)
