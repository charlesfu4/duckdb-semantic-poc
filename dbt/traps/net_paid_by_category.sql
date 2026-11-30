-- What a hand-writer types when they think "item" means the business key: join on i_item_id. Each natural
-- key has ~2 versions in TPC-DS, so every sale row is repeated once per version and net_paid inflates.
select i.category as item__category, ts.fiscal_year as metric_time__fiscal_year,
       sum(f.net_paid) as store_net_paid,
       sum(f.net_profit) / nullif(sum(f.net_paid), 0) as store_margin,
       count(distinct f.ticket_number) as store_baskets
from main.fct_store_sales f
left join main.dim_item rec on f.item_sk = rec.item_sk
left join main.dim_item i on rec.item_natural_id = i.item_natural_id
left join main.time_spine ts on date_trunc('day', f.sold_at) = ts.date_day
group by all
