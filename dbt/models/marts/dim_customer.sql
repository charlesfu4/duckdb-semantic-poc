-- One row per customer, exposed under three entity names (customer, bill_customer, ship_customer) so
-- catalog_sales can reach it in either role. MetricFlow needs a distinct column per entity.
select
  c_customer_sk as customer_sk,
  c_customer_sk as bill_customer_sk,
  c_customer_sk as ship_customer_sk,
  c_birth_country as birth_country,
  c_preferred_cust_flag as preferred_flag
from {{ source('tpcds', 'customer') }}
