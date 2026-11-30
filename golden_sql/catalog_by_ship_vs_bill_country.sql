WITH rss_10002_cte AS (
  SELECT
    birth_country
    , bill_customer_sk AS bill_customer
    , ship_customer_sk AS ship_customer
  FROM "warehouse"."main"."dim_customer" customer_src_10000
)

SELECT
  subq_3.birth_country AS bill_customer__birth_country
  , subq_5.birth_country AS ship_customer__birth_country
  , SUM(subq_1.__catalog_net_paid) AS catalog_net_paid
FROM (
  SELECT
    bill_customer_sk AS bill_customer
    , ship_customer_sk AS ship_customer
    , net_paid AS __catalog_net_paid
  FROM "warehouse"."main"."fct_catalog_sales" catalog_sales_src_10000
) subq_1
LEFT OUTER JOIN (
  SELECT
    bill_customer
    , birth_country
  FROM rss_10002_cte
) subq_3
ON
  subq_1.bill_customer = subq_3.bill_customer
LEFT OUTER JOIN (
  SELECT
    ship_customer
    , birth_country
  FROM rss_10002_cte
) subq_5
ON
  subq_1.ship_customer = subq_5.ship_customer
GROUP BY
  subq_3.birth_country
  , subq_5.birth_country
