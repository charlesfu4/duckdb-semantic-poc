-- Same YTD semantics as oracles/customers_and_ytd_by_month.sql (period_agg = first; see there), without customers.
-- MetricFlow drops months that have no YTD value, since this query has no second metric to keep them.
with daily as (select sold_at as d, sum(net_paid) as paid from main.fct_store_sales where sold_at is not null group by 1),
first_sale as (select date_trunc('year', d) as yr, min(d) as d0 from daily group by 1),
months as (select distinct date_trunc('month', date_day) as mo from main.time_spine),
anchor as (
  select m.mo, greatest(m.mo, f.d0) as day
  from months m join first_sale f on f.yr = date_trunc('year', m.mo)
  where greatest(m.mo, f.d0) < m.mo + interval 1 month
)
select a.mo as metric_time__month, sum(d.paid) as store_net_paid_ytd_rollup
from anchor a join daily d on d.d >= date_trunc('year', a.day) and d.d <= a.day
group by a.mo
