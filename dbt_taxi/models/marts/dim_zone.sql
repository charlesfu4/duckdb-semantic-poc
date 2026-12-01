-- Zones 264 (Unknown) and 265 (Outside of NYC) form the "Unknown" borough: their trips stay in the totals and are never airport trips.
select
  "LocationID" as zone_id,
  "LocationID" as pickup_zone_id,
  "LocationID" as dropoff_zone_id,
  case when "Borough" in ('Unknown', 'N/A') then 'Unknown' else "Borough" end as borough,
  "Zone" as zone_name,
  service_zone,
  "LocationID" in (1, 132, 138) as is_airport       -- EWR, JFK, LaGuardia
from {{ ref('raw_zones') }}
