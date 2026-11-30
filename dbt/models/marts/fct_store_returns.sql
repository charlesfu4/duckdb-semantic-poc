-- Grain: one returned ticket line. sold_at is carried from the originating sale so the cohort return
-- rate can aggregate returns on the sale's date instead of the return's date.
select
  sr.sr_ticket_number || '-' || sr.sr_item_sk as return_line_id,
  sr.sr_store_sk as store_sk,
  sr.sr_customer_sk as customer_sk,
  i.i_item_id as item_id,
  rd.d_date::timestamp as returned_at,
  sd.d_date::timestamp as sold_at,
  sr.sr_return_amt as return_amt
from {{ source('tpcds', 'store_returns') }} sr
join {{ source('tpcds', 'store_sales') }} ss
  on sr.sr_ticket_number = ss.ss_ticket_number and sr.sr_item_sk = ss.ss_item_sk   -- 1:1 (measured at SF1)
left join {{ source('tpcds', 'item') }} i on sr.sr_item_sk = i.i_item_sk
left join {{ source('tpcds', 'date_dim') }} rd on sr.sr_returned_date_sk = rd.d_date_sk
left join {{ source('tpcds', 'date_dim') }} sd on ss.ss_sold_date_sk = sd.d_date_sk
