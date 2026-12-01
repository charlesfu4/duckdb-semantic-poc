-- The yellow files as the lake holds them. The oracles read this, never a staging model or a mart.
select * from {{ taxi_raw('yellow') }}
