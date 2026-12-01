SELECT
  trips_src_10000.pickup_hour AS trip__pickup_hour
  , zone_src_10000.borough AS pickup_zone__borough
  , PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY (trips_src_10000.trip_minutes)) AS median_trip_minutes
FROM "warehouse"."main"."fct_trips" trips_src_10000
LEFT OUTER JOIN
  "warehouse"."main"."dim_zone" zone_src_10000
ON
  trips_src_10000.pu_zone_id = zone_src_10000.pickup_zone_id
GROUP BY
  trips_src_10000.pickup_hour
  , zone_src_10000.borough
