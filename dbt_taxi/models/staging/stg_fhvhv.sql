-- fhvhv has no payment_type and records every tip, so every trip is tip-eligible. trip_time is seconds.
select
  'fhvhv' as fleet,
  3 as fleet_no,
  regexp_extract(filename, 'month=(\d{4}-\d{2})', 1) as month,
  file_row_number,
  pickup_datetime as picked_at,
  trip_time as trip_seconds,
  PULocationID as pu_zone_id,
  DOLocationID as do_zone_id,
  null::bigint as payment_type,
  trip_miles,
  base_passenger_fare as base_fare,
  tips as tip,
  tolls,
  coalesce(cbd_congestion_fee, 0) as cbd_fee,
  true as tip_eligible
from {{ ref('raw_fhvhv') }}
