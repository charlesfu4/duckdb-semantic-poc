-- One row per item VERSION (surrogate i_item_sk). Facts carry the version that was current when the row
-- was recorded, so joining on it gives the category "as recorded on the sale". TPC-DS has ~2 versions per
-- natural key i_item_id: joining facts on the natural key instead double-counts (see traps/).
select
  i_item_sk as item_sk,
  i_item_id as item_natural_id,
  i_category as category,
  i_brand as brand
from {{ source('tpcds', 'item') }}
