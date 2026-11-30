-- Both channels stacked, then one sum per month: a month that only one channel has still gets its total.
-- Undated lines (sold_at is null) form the null-month row.
select date_trunc('month', sold_at) as metric_time__month, sum(net_paid) as total_net_paid
from (select sold_at, net_paid from main.fct_store_sales
      union all
      select sold_at, net_paid from main.fct_catalog_sales)
group by 1
