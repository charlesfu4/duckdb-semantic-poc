-- avg(cbd_congestion_fee) skips the rows where the column does not exist (before 2025-01), so the per-trip fee is the
-- January fee spread over no December trips: it overstates the fee per trip across the window.
-- Rows are limited to the file's month so the error is the NULL handling alone.
with u as (
  select tpep_pickup_datetime as p, cbd_congestion_fee from main.raw_yellow
  where strftime(tpep_pickup_datetime, '%Y-%m') = regexp_extract(filename, 'month=(\d{4}-\d{2})', 1)
  union all
  select lpep_pickup_datetime, cbd_congestion_fee from main.raw_green
  where strftime(lpep_pickup_datetime, '%Y-%m') = regexp_extract(filename, 'month=(\d{4}-\d{2})', 1)
  union all
  select pickup_datetime, cbd_congestion_fee from main.raw_fhvhv
  where strftime(pickup_datetime, '%Y-%m') = regexp_extract(filename, 'month=(\d{4}-\d{2})', 1)
), per_trip as (select avg(cbd_congestion_fee) as v from u)
select date_trunc('month', p) as metric_time__month, any_value((select v from per_trip)) as cbd_fee_per_trip,
       sum(cbd_congestion_fee) as cbd_fee_total, count(*) as trips
from u
group by all
