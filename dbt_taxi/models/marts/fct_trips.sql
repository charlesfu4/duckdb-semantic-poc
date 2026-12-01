-- Grain: one trip that passed the data-quality contract, any fleet. trip_id packs fleet, file month and row in the
-- file into one BIGINT (a string key over 285M rows would dominate memory).
select
  trip_id, fleet, picked_at, hour(picked_at) as pickup_hour, pu_zone_id, do_zone_id, payment_type,
  trip_seconds / 60.0 as trip_minutes, trip_miles, trip_miles > 0 as has_distance,
  base_fare, tip, tolls, cbd_fee, tip_eligible
from {{ ref('stg_trips') }}
where reject_reason is null
