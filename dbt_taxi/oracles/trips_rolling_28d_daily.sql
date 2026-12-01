-- Contract (DESIGN.md), written against the raw views: pickup in the file's month, fare >= 0, distance >= 0, 0 < duration <= 6 h.
with t as (
  select 'yellow' as fleet, tpep_pickup_datetime as p, regexp_extract(filename, 'month=(\d{4}-\d{2})', 1) as m,
         date_diff('second', tpep_pickup_datetime, tpep_dropoff_datetime) as secs, trip_distance as mi, fare_amount as fare,
         tip_amount as tip, coalesce(cbd_congestion_fee, 0) as cbd, payment_type as pay, PULocationID as pu, DOLocationID as dof
  from main.raw_yellow
  union all
  select 'green', lpep_pickup_datetime, regexp_extract(filename, 'month=(\d{4}-\d{2})', 1),
         date_diff('second', lpep_pickup_datetime, lpep_dropoff_datetime), trip_distance, fare_amount,
         tip_amount, coalesce(cbd_congestion_fee, 0), payment_type, PULocationID, DOLocationID
  from main.raw_green
  union all
  select 'fhvhv', pickup_datetime, regexp_extract(filename, 'month=(\d{4}-\d{2})', 1),
         trip_time, trip_miles, base_passenger_fare,
         tips, coalesce(cbd_congestion_fee, 0), null, PULocationID, DOLocationID
  from main.raw_fhvhv
), ok as (
  select * from t
  where strftime(p, '%Y-%m') = m and (fare < 0 or mi < 0 or secs <= 0 or secs > 21600) is not true
), d as (select p::date::timestamp as day, count(*) as n from ok group by all),
days as (select unnest(generate_series((select min(day) from d), (select max(day) from d), interval 1 day)) as day)
select days.day as metric_time__day,
       (select sum(n) from d where d.day <= days.day and d.day > days.day - interval 28 day) as trips_rolling_28d
from days
