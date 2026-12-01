-- Trips the contract dropped, so the report can show the reject rate per fleet and reason.
select trip_id, fleet, month, reject_reason from {{ ref('stg_trips') }} where reject_reason is not null
