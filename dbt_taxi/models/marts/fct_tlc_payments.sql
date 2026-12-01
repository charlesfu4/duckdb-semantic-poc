-- Yellow and green only: the fleets that record a payment type. fhvhv has none, and no entity links this
-- model to fct_trips, so a question that needs payment_type for fhvhv has no join path (refusals.yml).
select trip_id as tlc_payment_id, case payment_type when 1 then 'card' when 2 then 'cash' else 'other' end as payment_type
from {{ ref('fct_trips') }}
where fleet in ('yellow', 'green')
