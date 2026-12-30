-- The lake holds only full years. A year with fewer than 365 days means missing data. Every row returned is a failure.
select city, year, days
from {{ ref('city_year_climate') }}
where days not in (365, 366)
