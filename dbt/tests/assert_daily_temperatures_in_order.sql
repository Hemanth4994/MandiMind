-- The minimum is not above the average, and the average is not above the maximum.
-- The 0.01 margin is for the rounding of the average. Every row returned is a failure.
select city, obs_date, temp_min_c, temp_avg_c, temp_max_c
from {{ ref('daily_city_weather') }}
where temp_min_c - 0.01 > temp_avg_c
   or temp_avg_c - 0.01 > temp_max_c
