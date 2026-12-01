select unnest(range(date '{{ var("window_start") }}', date '{{ var("window_end") }}' + 1, interval 1 day))::timestamp as date_day
