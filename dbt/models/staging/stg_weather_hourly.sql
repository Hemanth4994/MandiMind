-- One row per city and hour: the history layer plus the recent layer.
-- History wins. A recent row is used only when the history has no data for that city and year.
-- So an hour can never appear twice, and when a year is loaded into the history later (final values),
-- its recent rows drop out by themselves.
with history as (
    select * from {{ ref('stg_weather_history') }}
),

history_city_years as (
    select distinct city, year from history
),

recent_only as (
    select r.*
    from {{ ref('stg_weather_recent') }} as r
    left join history_city_years as h
        on r.city = h.city and r.year = h.year
    where h.city is null
)

select city, ts, obs_date, year, temperature_c, humidity_pct, precipitation_mm,
       pressure_hpa, cloud_cover_pct, wind_kmh, data_source
from history

union all

select city, ts, obs_date, year, temperature_c, humidity_pct, precipitation_mm,
       pressure_hpa, cloud_cover_pct, wind_kmh, data_source
from recent_only
