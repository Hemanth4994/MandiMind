-- One row per city and day: the summary that dashboards and the agent read instead of 12 million hourly rows.
-- `data_source` says where the day comes from: 'history' (final values) or 'recent' (preliminary values of the newest days).
select
    city,
    obs_date,
    year,
    count(*)                          as hours,
    min(temperature_c)                as temp_min_c,
    max(temperature_c)                as temp_max_c,
    round(avg(temperature_c), 2)      as temp_avg_c,
    round(sum(precipitation_mm), 2)   as precipitation_mm,
    round(avg(humidity_pct), 1)       as humidity_avg_pct,
    round(avg(pressure_hpa), 1)       as pressure_avg_hpa,
    round(avg(cloud_cover_pct), 1)    as cloud_cover_avg_pct,
    round(avg(wind_kmh), 1)           as wind_avg_kmh,
    max(wind_kmh)                     as wind_max_kmh,
    max(data_source)                  as data_source
from {{ ref('stg_weather_hourly') }}
group by city, obs_date, year
