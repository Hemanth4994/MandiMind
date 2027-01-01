{{ config(severity='warn') }}
-- Every recent day should have all the cities that the history has. The top-up writes nothing unless all cities pass,
-- so a gap here means someone put a city on EXCLUDE_CITIES. That is allowed, so this test warns and does not fail.
-- Every row returned is a warning.
with all_cities as (
    select count(distinct city) as n from {{ ref('stg_weather_history') }}
),

per_day as (
    select obs_date, count(distinct city) as cities
    from {{ ref('stg_weather_recent') }}
    group by obs_date
)

select d.obs_date, d.cities as cities_that_day, a.n as cities_in_history
from per_day as d
cross join all_cities as a
where d.cities < a.n
