-- A city and hour must appear once in each layer. Two copies mean a file is in the lake twice
-- (for example an old Spark file left in S3 next to the new one, or a day file in two folders).
-- Every row returned is a failure.
select city, ts, count(*) as copies
from {{ ref('stg_weather_history') }}
group by city, ts
having count(*) > 1

union all

select city, ts, count(*) as copies
from {{ ref('stg_weather_recent') }}
group by city, ts
having count(*) > 1
