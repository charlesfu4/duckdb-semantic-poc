-- 4-4-5 retail calendar. TPC-DS date_dim's d_fy_* columns equal the calendar columns (measured: 0 of 73,049
-- rows differ), so it carries no fiscal hardship. We synthesize one: the fiscal year starts on the Sunday
-- nearest Feb 1, quarters are 13 weeks split 4-4-5, and a 53rd week lands in Q4/P12.
with days as (
  select unnest(range(date '1997-01-01', date '2005-01-01', interval 1 day))::date as date_day
), fy as (
  select y as fiscal_year,
         (make_date(y, 2, 4) - dayofweek(make_date(y, 2, 4)) * interval 1 day)::date as fy_start
  from range(1996, 2006) t(y)
), bounds as (
  select fiscal_year, fy_start, lead(fy_start) over (order by fiscal_year) as fy_next from fy
), placed as (
  select d.date_day, b.fiscal_year, (d.date_day - b.fy_start) // 7 as fiscal_week,
         least((d.date_day - b.fy_start) // 7 // 13, 3) as q0
  from days d join bounds b on d.date_day >= b.fy_start and d.date_day < b.fy_next
)
select
  date_day::timestamp as date_day,
  'FY' || fiscal_year as fiscal_year,
  'FY' || fiscal_year || '-Q' || (q0 + 1) as fiscal_quarter,
  'FY' || fiscal_year || '-P' || lpad((q0 * 3 + case when fiscal_week - q0 * 13 < 4 then 1
                                                       when fiscal_week - q0 * 13 < 8 then 2
                                                       else 3 end)::varchar, 2, '0') as fiscal_period
from placed
