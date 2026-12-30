-- Every day has 24 hourly rows (India has no daylight saving time). Every row returned is a failure.
select city, obs_date, hours
from {{ ref('daily_city_weather') }}
where hours <> 24
