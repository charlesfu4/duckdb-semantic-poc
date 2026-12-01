-- store_customers: distinct customers per month. store_net_paid_ytd uses period_agg = last: each month
-- reports the YTD value on its last time-spine day, i.e. net_paid from Jan 1 through month-end inclusive.
-- A day has a YTD value once any sale has happened in its year, so a month whose last day precedes the
-- year's first sale has none. Written from daily totals.
-- Shape: a month with sales always appears (its last day is on or after a sale); a month without
-- sales appears only when its year already has sales (customers null); undated sales form a null-month row.
with daily as (select sold_at as d, sum(net_paid) as paid from main.fct_store_sales where sold_at is not null group by 1),
first_sale as (select date_trunc('year', d) as yr, min(d) as d0 from daily group by 1),
months as (select date_trunc('month', date_day) as mo, max(date_day) as last_day from main.time_spine group by 1),
anchor as (
  select m.mo, m.last_day as day
  from months m join first_sale f on f.yr = date_trunc('year', m.mo)
  where m.last_day >= f.d0
),
ytd as (
  select a.mo, sum(d.paid) as v
  from anchor a join daily d on d.d >= date_trunc('year', a.day) and d.d <= a.day
  group by a.mo
),
cust as (select date_trunc('month', sold_at) as mo, count(distinct customer_sk) as n from main.fct_store_sales group by 1)
select coalesce(cust.mo, ytd.mo) as metric_time__month, cust.n as store_customers, ytd.v as store_net_paid_ytd
from cust full join ytd on cust.mo = ytd.mo
