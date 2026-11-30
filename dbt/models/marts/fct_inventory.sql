-- Grain: weekly snapshot per (item version, warehouse). Semi-additive: never sum across snapshot_at.
select
  inv.inv_item_sk || '-' || inv.inv_warehouse_sk || '-' || inv.inv_date_sk as inventory_snapshot_id,
  inv.inv_item_sk as item_sk,
  inv.inv_warehouse_sk as warehouse_sk,
  d.d_date::timestamp as snapshot_at,
  inv.inv_quantity_on_hand as quantity_on_hand
from {{ source('tpcds', 'inventory') }} inv
join {{ source('tpcds', 'date_dim') }} d on inv.inv_date_sk = d.d_date_sk
