-- A city and hour must appear once. Two copies mean a file is in the lake twice
-- (for example an old Spark file left in S3 next to the new one). Every row returned is a failure.
select city, ts, count(*) as copies
from {{ source('lake', 'weather_curated') }}
group by city, ts
having count(*) > 1
