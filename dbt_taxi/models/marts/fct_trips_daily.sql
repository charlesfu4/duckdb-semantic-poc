-- Grain: one calendar day. A rollup that exists only for the rolling metric: MetricFlow compiles a windowed
-- cumulative metric into a range join of every spine day against every input row in the window, so on the
-- trip-grain fact that work grows as trips x days. On this model it is days x 28.
select picked_at::date::timestamp as picked_on, count(*) as trips
from {{ ref('fct_trips') }}
group by 1
