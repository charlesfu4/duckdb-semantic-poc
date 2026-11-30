-- Grain: one calendar day. A rollup that exists only for cumulative metrics. MetricFlow compiles grain_to_date
-- metrics into a range join of every time-spine day against every fact row earlier in the period, so on the
-- line-grain fact that work grows as rows x days (43.7 s at SF1, measured). On this model it is days x days.
select
  sold_at as sold_on,
  sum(net_paid) as net_paid
from {{ ref('fct_store_sales') }}
where sold_at is not null
group by 1
