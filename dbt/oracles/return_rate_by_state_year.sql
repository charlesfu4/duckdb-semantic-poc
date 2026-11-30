-- Hand-written answer, independent of MetricFlow. Aggregate each fact on its own clock first, then join.
with s as (
  select date_trunc('year', f.sold_at) as metric_time__year, st.state as store__state, sum(f.net_paid) as store_net_paid
  from main.fct_store_sales f left join main.dim_store st using (store_sk) group by all
), r as (
  select date_trunc('year', f.returned_at) as metric_time__year, st.state as store__state, sum(f.return_amt) as store_return_amt
  from main.fct_store_returns f left join main.dim_store st using (store_sk) group by all
), rc as (
  select date_trunc('year', f.sold_at) as metric_time__year, st.state as store__state, sum(f.return_amt) as by_sale
  from main.fct_store_returns f left join main.dim_store st using (store_sk) group by all
)
-- Null-safe keys: ~4.5% of sales have no date and some have no store. A plain USING join drops those
-- groups into separate half-empty rows; MetricFlow joins them null-safely (found by this oracle diffing).
, k as (select metric_time__year, store__state from s union select metric_time__year, store__state from r
        union select metric_time__year, store__state from rc)
select k.metric_time__year, k.store__state, s.store_net_paid, r.store_return_amt,
       r.store_return_amt / nullif(s.store_net_paid, 0) as store_return_rate,
       rc.by_sale / nullif(s.store_net_paid, 0) as store_return_rate_cohort
from k
left join s  on s.metric_time__year  is not distinct from k.metric_time__year and s.store__state  is not distinct from k.store__state
left join r  on r.metric_time__year  is not distinct from k.metric_time__year and r.store__state  is not distinct from k.store__state
left join rc on rc.metric_time__year is not distinct from k.metric_time__year and rc.store__state is not distinct from k.store__state
