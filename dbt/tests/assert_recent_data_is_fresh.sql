-- The daily top-up must keep running. It loads days up to 7 days before today, so a healthy newest day is 7 days old
-- (8 just before the next run). One missed run is allowed: the alarm already sent an email for it.
-- The test fails when the newest recent day is more than 9 days old, or when there are no recent days at all.
-- A row returned is a failure.
select newest_day
from (select max(obs_date) as newest_day from {{ ref('stg_weather_recent') }})
where newest_day is null
   or newest_day < date_add('day', -9, current_date)
