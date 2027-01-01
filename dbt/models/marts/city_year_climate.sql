-- One row per city and year. A wet day has at least 1 mm of rain. A hot day reaches 40 degrees C.
-- Only full years from the history. The recent days are left out on purpose: a year with 20 days is not a climate year.
select
    city,
    year,
    count(*)                           as days,
    round(avg(temp_avg_c), 2)          as temp_avg_c,
    max(temp_max_c)                    as hottest_temp_c,
    min(temp_min_c)                    as coldest_temp_c,
    round(sum(precipitation_mm), 1)    as precipitation_mm,
    count_if(precipitation_mm >= 1.0)  as wet_days,
    count_if(temp_max_c >= 40.0)       as hot_days_40c
from {{ ref('daily_city_weather') }}
where data_source = 'history'
group by city, year
