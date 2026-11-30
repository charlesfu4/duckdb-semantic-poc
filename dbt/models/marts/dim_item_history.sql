-- SCD2 over the natural key i_item_id. TPC-DS end dates are inclusive (a version ends 1999-10-27, the next
-- starts 1999-10-28); MetricFlow's as-of join is half-open (metric_time < valid_to), so shift by one day
-- or every boundary day falls into no version.
select
  i_item_id as item_id,
  i_rec_start_date::timestamp as valid_from,
  (i_rec_end_date + 1)::timestamp as valid_to,
  i_category as category,
  i_brand as brand
from {{ source('tpcds', 'item') }}
