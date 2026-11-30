-- store_customers: distinct customers per month. store_net_paid_ytd: MetricFlow's cumulative default
-- (period_agg = first) reports the YTD value on the first day of the month that has one, i.e. net_paid
-- from Jan 1 through that day inclusive, not the month-end YTD. A day has a YTD value once any sale has
-- happened in its year (so Jan 1998 starts on the first sale day, not on Jan 1). Written from daily totals.
-- Shape: a month with sales always appears (ytd null when the year has no sale yet); a month without
-- sales appears only when its year already has sales (customers null); undated sales form a null-month row.
with daily as (select sold_at as d, sum(net_paid) as paid from main.fct_store_sales where sold_at is not null group by 1),
first_sale as (select date_trunc('year', d) as yr, min(d) as d0 from daily group by 1),
months as (select distinct date_trunc('month', date_day) as mo from main.time_spine),
anchor as (
  select m.mo, greatest(m.mo, f.d0) as day
  from months m join first_sale f on f.yr = date_trunc('year', m.mo)
  where greatest(m.mo, f.d0) < m.mo + interval 1 month
),
ytd as (
  select a.mo, sum(d.paid) as v
  from anchor a join daily d on d.d >= date_trunc('year', a.day) and d.d <= a.day
  group by a.mo
),
cust as (select date_trunc('month', sold_at) as mo, count(distinct customer_sk) as n from main.fct_store_sales group by 1)
select coalesce(cust.mo, ytd.mo) as metric_time__month, cust.n as store_customers, ytd.v as store_net_paid_ytd
from cust full join ytd on cust.mo = ytd.mo
