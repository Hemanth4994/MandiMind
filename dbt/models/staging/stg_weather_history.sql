-- The history layer: one row per city and hour, with readable names and units.
-- It comes from the Spark output (final ERA5 values, complete years only).
-- `ts` is local time (India): the loader asked the API for the Asia/Kolkata time zone.
-- `year` is the partition column, so a filter on it reads only those year folders.
select
    city,
    ts,
    cast(ts as date)       as obs_date,
    year,
    temperature_2m         as temperature_c,
    relative_humidity_2m   as humidity_pct,
    precipitation          as precipitation_mm,
    surface_pressure       as pressure_hpa,
    cloud_cover            as cloud_cover_pct,
    wind_speed_10m         as wind_kmh,
    'history'              as data_source
from {{ source('lake', 'weather_curated') }}
