-- Sum total_amount over the union of the files. fhvhv has no total_amount, so it drops out; yellow and green
-- add taxes and tips to the fare, and nothing is cleaned.
with u as (
  select 'yellow' as fleet, tpep_pickup_datetime as p, total_amount from main.raw_yellow
  union all
  select 'green', lpep_pickup_datetime, total_amount from main.raw_green
)
select date_trunc('month', p) as metric_time__month, fleet as trip__fleet, sum(total_amount) as base_fare, count(*) as trips
from u
group by all
