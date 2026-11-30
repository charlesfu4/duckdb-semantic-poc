-- Grain: weekly snapshot per (item version, warehouse). Semi-additive: never sum across snapshot_at.
select
  inv.inv_item_sk || '-' || inv.inv_warehouse_sk || '-' || inv.inv_date_sk as inventory_snapshot_id,
  i.i_item_id as item_id,
  inv.inv_warehouse_sk as warehouse_sk,
  d.d_date::timestamp as snapshot_at,
  inv.inv_quantity_on_hand as quantity_on_hand
from {{ source('tpcds', 'inventory') }} inv
join {{ source('tpcds', 'item') }} i on inv.inv_item_sk = i.i_item_sk
join {{ source('tpcds', 'date_dim') }} d on inv.inv_date_sk = d.d_date_sk
