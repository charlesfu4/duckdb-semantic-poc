-- Grain: one ticket line. item_sk is the item version recorded on the sale (SCD2 "as recorded").
select
  ss.ss_ticket_number || '-' || ss.ss_item_sk as sale_line_id,
  ss.ss_ticket_number as ticket_number,
  ss.ss_item_sk as item_sk,
  ss.ss_customer_sk as customer_sk,
  ss.ss_store_sk as store_sk,
  d.d_date::timestamp as sold_at,          -- null for ~4.5% of lines (measured at SF1); kept, not filtered
  ss.ss_quantity as quantity,
  ss.ss_net_paid as net_paid,
  ss.ss_net_profit as net_profit
from {{ source('tpcds', 'store_sales') }} ss
left join {{ source('tpcds', 'date_dim') }} d on ss.ss_sold_date_sk = d.d_date_sk
