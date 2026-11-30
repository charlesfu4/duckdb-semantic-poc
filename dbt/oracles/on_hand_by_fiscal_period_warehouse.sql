-- Closing balance: the latest snapshot date inside each fiscal period (across all warehouses, matching
-- MetricFlow's window over metric_time), summed across items and warehouses at that date.
with t as (
  select f.*, ts.fiscal_period, w.state
  from main.fct_inventory f
  join main.time_spine ts on f.snapshot_at = ts.date_day
  left join main.dim_warehouse w using (warehouse_sk)
), last_snap as (
  select fiscal_period, max(snapshot_at) as snapshot_at from t group by 1
)
select t.fiscal_period as metric_time__fiscal_period, t.state as warehouse__state, sum(t.quantity_on_hand) as units_on_hand
from t join last_snap using (fiscal_period, snapshot_at)
group by all
