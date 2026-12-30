-- The same three questions on the raw table and on the curated (Spark) table.
-- Run each one in the Athena console (workgroup: mandimind) and write down "Data scanned" and "Run time".
-- Run each query 3 times and keep the middle value for run time.
-- Before the raw queries: register the partitions once (see infra/README.md).

-- 1. All data
SELECT year, count(*) AS n_rows, round(avg(temperature_2m), 2) AS avg_temp
FROM mandimind.weather_raw
GROUP BY year ORDER BY year;

SELECT year, count(*) AS n_rows, round(avg(temperature_2m), 2) AS avg_temp
FROM mandimind.weather_curated
GROUP BY year ORDER BY year;

-- 2. One year
SELECT count(*) AS n_rows, round(avg(temperature_2m), 2) AS avg_temp
FROM mandimind.weather_raw
WHERE year = 2025;

SELECT count(*) AS n_rows, round(avg(temperature_2m), 2) AS avg_temp
FROM mandimind.weather_curated
WHERE year = 2025;

-- 3. One city and year
SELECT count(*) AS n_rows, round(avg(temperature_2m), 2) AS avg_temp
FROM mandimind.weather_raw
WHERE year = 2025 AND city = 'pune';

SELECT count(*) AS n_rows, round(avg(temperature_2m), 2) AS avg_temp
FROM mandimind.weather_curated
WHERE year = 2025 AND city = 'pune';
