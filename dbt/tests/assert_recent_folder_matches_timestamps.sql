-- A day file must hold only the hours of its own day. The day in the folder name (obs_date) must equal the day of `ts`.
-- A difference means a file is in the wrong folder, or the time zone is wrong. Every row returned is a failure.
select city, ts, obs_date
from {{ ref('stg_weather_recent') }}
where obs_date <> cast(ts as date)
