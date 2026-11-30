-- Grain: one catalog order line. Two customer roles (bill/ship differ on ~11% of lines at SF1, measured)
-- and two dates (sold/shipped).
select
  cs.cs_order_number || '-' || cs.cs_item_sk as catalog_line_id,
  cs.cs_bill_customer_sk as bill_customer_sk,
  cs.cs_ship_customer_sk as ship_customer_sk,
  sd.d_date::timestamp as sold_at,
  shd.d_date::timestamp as shipped_at,
  cs.cs_net_paid as net_paid
from {{ source('tpcds', 'catalog_sales') }} cs
left join {{ source('tpcds', 'date_dim') }} sd on cs.cs_sold_date_sk = sd.d_date_sk
left join {{ source('tpcds', 'date_dim') }} shd on cs.cs_ship_date_sk = shd.d_date_sk
