-- Demand against temperature, in 2 degree steps. It rises slowly to about 22 degrees, then steeply.
SELECT
    CAST(w.temp / 2 AS INTEGER) * 2 AS temp_from,
    ROUND(AVG(d.mw)) AS mw,
    COUNT(*) AS hours
FROM hourly AS d
JOIN weather AS w ON w.ts = d.ts
WHERE d.mw IS NOT NULL AND w.temp IS NOT NULL
GROUP BY temp_from
HAVING COUNT(*) >= 100
ORDER BY temp_from;
