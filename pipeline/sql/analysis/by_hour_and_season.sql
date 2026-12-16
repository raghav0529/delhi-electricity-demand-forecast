-- Average demand (MW) at each hour of the day, by Delhi season.
SELECT
    CASE
        WHEN CAST(strftime('%m', day) AS INTEGER) IN (12, 1, 2) THEN 'Winter'
        WHEN CAST(strftime('%m', day) AS INTEGER) IN (3, 4, 5, 6) THEN 'Summer'
        WHEN CAST(strftime('%m', day) AS INTEGER) IN (7, 8, 9) THEN 'Monsoon'
        ELSE 'Autumn'
    END AS season,
    hour,
    ROUND(AVG(mw)) AS mw,
    COUNT(mw) AS hours
FROM hourly
WHERE mw IS NOT NULL
GROUP BY season, hour
ORDER BY season, hour;
