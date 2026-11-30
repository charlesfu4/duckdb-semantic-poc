-- Current store attributes only (store is also SCD2 in TPC-DS: 12 rows, 6 natural keys at SF1).
-- Sales reference store by surrogate, so "as recorded" is the honest default here.
select s_store_sk as store_sk, s_store_name as store_name, s_state as state
from {{ source('tpcds', 'store') }}
