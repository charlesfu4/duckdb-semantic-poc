-- Conformed shape shared by the three fleets. Money is named by what it is: base_fare is the metered fare before
-- tips, tolls and surcharges. cbd_congestion_fee does not exist before 2025-01 (NULL after union_by_name): NULL means 0.
select
  'yellow' as fleet,
  1 as fleet_no,
  regexp_extract(filename, 'month=(\d{4}-\d{2})', 1) as month,
  file_row_number,
  tpep_pickup_datetime as picked_at,
  date_diff('second', tpep_pickup_datetime, tpep_dropoff_datetime) as trip_seconds,
  PULocationID as pu_zone_id,
  DOLocationID as do_zone_id,
  payment_type,
  trip_distance as trip_miles,
  fare_amount as base_fare,
  tip_amount as tip,
  tolls_amount as tolls,
  coalesce(cbd_congestion_fee, 0) as cbd_fee,
  coalesce(payment_type = 1, false) as tip_eligible          -- cash tips are not recorded; payment_type 0 and NULL are unknown
from {{ ref('raw_yellow') }}
