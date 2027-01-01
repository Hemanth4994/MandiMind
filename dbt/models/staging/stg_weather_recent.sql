-- The recent layer: the newest days, written every day by the Lambda top-up (preliminary values).
-- Same columns as stg_weather_history. `obs_date` comes from the folder name; a test checks it against `ts`.
select
    city,
    ts,
    cast(obs_date as date)        as obs_date,
    cast(year(ts) as integer)     as year,
    temperature_2m                as temperature_c,
    relative_humidity_2m          as humidity_pct,
    precipitation                 as precipitation_mm,
    surface_pressure              as pressure_hpa,
    cloud_cover                   as cloud_cover_pct,
    wind_speed_10m                as wind_kmh,
    'recent'                      as data_source
from {{ source('lake', 'weather_recent') }}
