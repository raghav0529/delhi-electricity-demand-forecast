-- Working days against Saturdays, Sundays and public holidays.
SELECT
    CASE
        WHEN h.name IS NOT NULL THEN 'Holiday'
        WHEN strftime('%w', d.day) = '0' THEN 'Sunday'
        WHEN strftime('%w', d.day) = '6' THEN 'Saturday'
        ELSE 'Weekday'
    END AS day_type,
    d.hour,
    ROUND(AVG(d.mw)) AS mw,
    COUNT(d.mw) AS hours
FROM hourly AS d
LEFT JOIN holiday AS h ON h.day = d.day
WHERE d.mw IS NOT NULL
GROUP BY day_type, d.hour
ORDER BY day_type, d.hour;
