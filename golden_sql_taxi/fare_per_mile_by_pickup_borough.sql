WITH sma_10001_cte AS (
  SELECT
    pu_zone_id AS pickup_zone
    , has_distance AS trip__has_distance
    , base_fare AS __fare_with_distance
    , trip_miles AS __trip_miles
  FROM "warehouse"."main"."fct_trips" trips_src_10000
)

, rss_10004_cte AS (
  SELECT
    borough
    , pickup_zone_id AS pickup_zone
  FROM "warehouse"."main"."dim_zone" zone_src_10000
)

SELECT
  pickup_zone__borough AS pickup_zone__borough
  , CAST(fare_with_distance AS DOUBLE) / CAST(NULLIF(trip_miles, 0) AS DOUBLE) AS fare_per_mile
FROM (
  SELECT
    COALESCE(subq_9.pickup_zone__borough, subq_17.pickup_zone__borough) AS pickup_zone__borough
    , MAX(subq_9.fare_with_distance) AS fare_with_distance
    , MAX(subq_17.trip_miles) AS trip_miles
  FROM (
    SELECT
      pickup_zone__borough
      , SUM(fare_with_distance) AS fare_with_distance
    FROM (
      SELECT
        sma_10001_cte.trip__has_distance AS trip__has_distance
        , rss_10004_cte.borough AS pickup_zone__borough
        , sma_10001_cte.__fare_with_distance AS fare_with_distance
      FROM sma_10001_cte
      LEFT OUTER JOIN
        rss_10004_cte
      ON
        sma_10001_cte.pickup_zone = rss_10004_cte.pickup_zone
    ) subq_5
    WHERE trip__has_distance = true
    GROUP BY
      pickup_zone__borough
  ) subq_9
  FULL OUTER JOIN (
    SELECT
      rss_10004_cte.borough AS pickup_zone__borough
      , SUM(sma_10001_cte.__trip_miles) AS trip_miles
    FROM sma_10001_cte
    LEFT OUTER JOIN
      rss_10004_cte
    ON
      sma_10001_cte.pickup_zone = rss_10004_cte.pickup_zone
    GROUP BY
      rss_10004_cte.borough
  ) subq_17
  ON
    subq_9.pickup_zone__borough = subq_17.pickup_zone__borough
  GROUP BY
    COALESCE(subq_9.pickup_zone__borough, subq_17.pickup_zone__borough)
) subq_18
