-- As-of join on the natural key. Joining on item_version_sk instead gives a different answer
-- (Books at SF0.1: 50.13M as-of vs 51.00M by surrogate, measured).
select h.category as item__category, ts.fiscal_year as metric_time__fiscal_year,
       sum(f.net_paid) as store_net_paid,
       sum(f.net_profit) / nullif(sum(f.net_paid), 0) as store_margin,
       count(distinct f.ticket_number) as store_baskets
from main.fct_store_sales f
left join main.dim_item_history h
  on f.item_id = h.item_id and f.sold_at >= h.valid_from and (f.sold_at < h.valid_to or h.valid_to is null)
left join main.time_spine ts on date_trunc('day', f.sold_at) = ts.date_day
group by all
