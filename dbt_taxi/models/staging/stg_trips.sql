-- Every trip of the tier's fleets with the data-quality verdict (DESIGN.md, "Data-quality contract").
-- reject_reason is NULL for a trip that counts. The first rule that fires names the reason.
with unioned as (
  {% for f in var('fleets') -%}
  select * from {{ ref('stg_' ~ f) }}
  {{ 'union all' if not loop.last }}
  {% endfor %}
)
select
  fleet_no * 100000000000000000 + replace(month, '-', '')::bigint * 1000000000 + file_row_number as trip_id,
  * exclude (fleet_no, file_row_number),
  case when strftime(picked_at, '%Y-%m') is distinct from month then 'out_of_month'
       when base_fare < 0 then 'negative_fare'
       when trip_miles < 0 then 'negative_distance'
       when trip_seconds <= 0 or trip_seconds > 6 * 3600 then 'bad_duration'
  end as reject_reason
from unioned
