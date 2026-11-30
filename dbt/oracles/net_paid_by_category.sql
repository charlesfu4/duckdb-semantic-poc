-- SCD2 "as recorded": join on the item version surrogate the sale row carries.
select i.category as item__category, ts.fiscal_year as metric_time__fiscal_year,
       sum(f.net_paid) as store_net_paid,
       sum(f.net_profit) / nullif(sum(f.net_paid), 0) as store_margin,
       count(distinct f.ticket_number) as store_baskets
from main.fct_store_sales f
left join main.dim_item i on f.item_sk = i.item_sk
left join main.time_spine ts on date_trunc('day', f.sold_at) = ts.date_day
group by all
