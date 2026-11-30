select w_warehouse_sk as warehouse_sk, w_warehouse_name as warehouse_name, w_state as state
from {{ source('tpcds', 'warehouse') }}
