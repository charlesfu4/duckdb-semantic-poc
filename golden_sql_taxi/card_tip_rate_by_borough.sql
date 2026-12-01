SELECT
  pickup_zone__borough
  , CAST(card_tips AS DOUBLE) / CAST(NULLIF(card_fare, 0) AS DOUBLE) AS card_tip_rate
FROM (
  SELECT
    pickup_zone__borough
    , SUM(card_tips) AS card_tips
    , SUM(card_fare) AS card_fare
  FROM (
    SELECT
      trips_src_10000.tip_eligible AS trip__tip_eligible
      , zone_src_10000.borough AS pickup_zone__borough
      , trips_src_10000.tip AS card_tips
      , trips_src_10000.base_fare AS card_fare
    FROM "warehouse"."main"."fct_trips" trips_src_10000
    LEFT OUTER JOIN
      "warehouse"."main"."dim_zone" zone_src_10000
    ON
      trips_src_10000.pu_zone_id = zone_src_10000.pickup_zone_id
  ) subq_5
  WHERE trip__tip_eligible = true
  GROUP BY
    pickup_zone__borough
) subq_9
