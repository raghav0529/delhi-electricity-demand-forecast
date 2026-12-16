-- Model inputs for every hour of day D, using only what is known at 10:00 IST on D-1.
-- "hourly" has one row for every hour (mw is NULL where data is missing), so
-- moving back 24 rows is exactly 24 hours. India has no daylight saving.
DROP TABLE IF EXISTS features;

CREATE TABLE features AS
WITH lagged AS (
    SELECT
        ts, day, hour, mw,
        LAG(mw, 168) OVER by_time AS lag_week,
        -- At 10:00 on D-1 only hours 00-09 of D-1 are complete. Later hours use D-2.
        CASE WHEN hour <= 9 THEN LAG(mw, 24) OVER by_time
             ELSE LAG(mw, 48) OVER by_time END AS lag_recent,
        CASE WHEN hour <= 9 THEN 1 ELSE 2 END AS lag_recent_days
    FROM hourly
    WINDOW by_time AS (ORDER BY ts)
),
same_hour AS (
    -- Average of this hour over the last 7 days that are already complete.
    SELECT
        ts,
        CASE WHEN hour <= 9 THEN
            CASE WHEN COUNT(mw) OVER up_to_d1 >= 5 THEN AVG(mw) OVER up_to_d1 END
        ELSE
            CASE WHEN COUNT(mw) OVER up_to_d2 >= 5 THEN AVG(mw) OVER up_to_d2 END
        END AS same_hour_avg
    FROM hourly
    WINDOW
        up_to_d1 AS (PARTITION BY hour ORDER BY day ROWS BETWEEN 7 PRECEDING AND 1 PRECEDING),
        up_to_d2 AS (PARTITION BY hour ORDER BY day ROWS BETWEEN 8 PRECEDING AND 2 PRECEDING)
),
rolling AS (
    SELECT
        ts, day, hour,
        CASE WHEN COUNT(mw) OVER last_day >= 18 THEN AVG(mw) OVER last_day END AS day_avg,
        CASE WHEN COUNT(mw) OVER last_week >= 134 THEN AVG(mw) OVER last_week END AS week_avg
    FROM hourly
    WINDOW
        last_day AS (ORDER BY ts ROWS BETWEEN 23 PRECEDING AND CURRENT ROW),
        last_week AS (ORDER BY ts ROWS BETWEEN 167 PRECEDING AND CURRENT ROW)
),
corrected AS (
    -- The forecast runs warm or cool for weeks at a time. Take off its own average miss at this
    -- hour over the 30 days ending on D-2, all of which are complete at 10:00 on D-1.
    SELECT
        ts, temp, humidity,
        temp_forecast - COALESCE(
            CASE WHEN COUNT(temp_forecast - temp) OVER recent >= 14
                 THEN AVG(temp_forecast - temp) OVER recent END, 0) AS temp_forecast,
        humidity_forecast - COALESCE(
            CASE WHEN COUNT(humidity_forecast - humidity) OVER recent >= 14
                 THEN AVG(humidity_forecast - humidity) OVER recent END, 0) AS humidity_forecast
    FROM weather
    WINDOW recent AS (PARTITION BY substr(ts, 12) ORDER BY ts ROWS BETWEEN 31 PRECEDING AND 2 PRECEDING)
),
at_issue AS (
    -- The row for hour 09 (09:00-09:59) is the last one complete at 10:00.
    SELECT DATE(day, '+1 day') AS target_day, day_avg, week_avg
    FROM rolling
    WHERE hour = 9
)
SELECT
    l.ts, l.day, l.hour, l.mw,
    l.lag_week, l.lag_recent, l.lag_recent_days,
    s.same_hour_avg, i.day_avg, i.week_avg,
    CAST(strftime('%w', l.day) AS INTEGER) AS weekday,
    CAST(strftime('%m', l.day) AS INTEGER) AS month,
    h.name IS NOT NULL AS holiday,
    w.temp, w.humidity, w.temp_forecast, w.humidity_forecast,
    MAX(w.temp) OVER (PARTITION BY l.day) AS temp_max,
    MAX(w.temp_forecast) OVER (PARTITION BY l.day) AS temp_max_forecast
FROM lagged AS l
JOIN same_hour AS s ON s.ts = l.ts
LEFT JOIN at_issue AS i ON i.target_day = l.day
LEFT JOIN holiday AS h ON h.day = l.day
LEFT JOIN corrected AS w ON w.ts = l.ts;

CREATE UNIQUE INDEX features_ts ON features (ts);
