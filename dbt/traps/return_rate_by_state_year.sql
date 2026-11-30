-- What a hand-writer types first: join the facts on the shared dimension, then sum. Each sale row is
-- repeated once per return row in the same (state, year), so store_net_paid is inflated (chasm trap).
-- slbench reports how far this lands from the oracle; it is evidence for why the semantic layer exists.
select date_trunc('year', s.sold_at) as metric_time__year, st.state as store__state,
       sum(s.net_paid) as store_net_paid, sum(r.return_amt) as store_return_amt,
       sum(r.return_amt) / sum(s.net_paid) as store_return_rate,
       null::double as store_return_rate_cohort
from main.fct_store_sales s
join main.dim_store st using (store_sk)
left join main.fct_store_returns r
  on r.store_sk = s.store_sk and date_trunc('year', r.returned_at) = date_trunc('year', s.sold_at)
group by all
