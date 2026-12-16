-- April to June of 2019, 2020 (national lockdown) and 2021, month by month.
SELECT strftime('%Y', day) AS year, strftime('%m', day) AS month,
       ROUND(AVG(mw)) AS mw, COUNT(mw) AS hours
FROM hourly
WHERE mw IS NOT NULL
  AND strftime('%Y', day) IN ('2019', '2020', '2021')
  AND strftime('%m', day) IN ('03', '04', '05', '06')
GROUP BY year, month
ORDER BY month, year;
