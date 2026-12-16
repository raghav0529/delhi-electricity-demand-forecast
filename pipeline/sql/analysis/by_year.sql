-- Average and highest hourly demand each year, with growth on the year before.
-- Growth is left empty unless both years have at least 90% of their hours and run to 31 December.
WITH yearly AS (
    SELECT
        strftime('%Y', day) AS year,
        AVG(mw) AS mean_mw,
        MAX(mw) AS peak_mw,
        MAX(day) LIKE '%-12-31' AS finished,
        100.0 * COUNT(mw) / (CASE WHEN CAST(strftime('%Y', day) AS INTEGER) % 4 = 0
                                  THEN 8784 ELSE 8760 END) AS coverage_pct
    FROM hourly
    GROUP BY year
    HAVING COUNT(mw) > 1000
)
SELECT
    year,
    ROUND(mean_mw) AS mean_mw,
    ROUND(peak_mw) AS peak_mw,
    CASE WHEN finished AND coverage_pct >= 90 AND LAG(coverage_pct) OVER (ORDER BY year) >= 90
         THEN ROUND(100.0 * (mean_mw / LAG(mean_mw) OVER (ORDER BY year) - 1), 1) END AS growth_pct,
    ROUND(coverage_pct, 1) AS coverage_pct
FROM yearly
ORDER BY year;
