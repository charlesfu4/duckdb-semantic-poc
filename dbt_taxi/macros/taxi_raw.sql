{# The raw files of one fleet for the tier's months, read with union_by_name: files before 2025-01 lack cbd_congestion_fee
   (it reads NULL). filename and file_row_number identify a row. A fleet outside the tier gets an empty relation with the
   columns the models and oracles use, so every query over the raw views has one shape at every tier. #}
{% macro taxi_raw(fleet) %}
{%- set used = {
  'yellow': {'tpep_pickup_datetime': 'timestamp', 'tpep_dropoff_datetime': 'timestamp', 'PULocationID': 'integer',
             'DOLocationID': 'integer', 'payment_type': 'bigint', 'trip_distance': 'double', 'fare_amount': 'double',
             'tip_amount': 'double', 'tolls_amount': 'double', 'total_amount': 'double', 'cbd_congestion_fee': 'double'},
  'green': {'lpep_pickup_datetime': 'timestamp', 'lpep_dropoff_datetime': 'timestamp', 'PULocationID': 'integer',
            'DOLocationID': 'integer', 'payment_type': 'bigint', 'trip_distance': 'double', 'fare_amount': 'double',
            'tip_amount': 'double', 'tolls_amount': 'double', 'total_amount': 'double', 'cbd_congestion_fee': 'double'},
  'fhvhv': {'pickup_datetime': 'timestamp', 'dropoff_datetime': 'timestamp', 'PULocationID': 'integer',
            'DOLocationID': 'integer', 'trip_miles': 'double', 'trip_time': 'bigint', 'base_passenger_fare': 'double',
            'tips': 'double', 'tolls': 'double', 'cbd_congestion_fee': 'double'}} -%}
{% if fleet in var('fleets') -%}
read_parquet([{% for m in var('months') %}'{{ var('lake_root') }}/{{ fleet }}/month={{ m }}/{{ fleet }}_tripdata_{{ m }}.parquet'{{ ',' if not loop.last }}{% endfor %}],
             union_by_name = true, filename = true, file_row_number = true)
{%- else -%}
(select {% for c, t in used[fleet].items() %}null::{{ t }} as {{ c }}, {% endfor %}null::varchar as filename, null::bigint as file_row_number where false)
{%- endif %}
{% endmacro %}
