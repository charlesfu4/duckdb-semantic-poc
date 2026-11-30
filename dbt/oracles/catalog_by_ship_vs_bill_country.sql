-- Role-playing dimension: one customer table looked up twice, once per role, by customer_sk (not by the
-- per-role key columns MetricFlow uses). Lines with an unknown customer in either role keep a null country.
with c as (select customer_sk, birth_country from main.dim_customer)
select b.birth_country as bill_customer__birth_country,
       s.birth_country as ship_customer__birth_country,
       sum(f.net_paid) as catalog_net_paid
from main.fct_catalog_sales f
left join c b on b.customer_sk = f.bill_customer_sk
left join c s on s.customer_sk = f.ship_customer_sk
group by all
