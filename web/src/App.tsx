import { useEffect, useState } from "react";
import { type Analysis, type Day, type Errors, get, type Refresh, type Summary } from "./api";
import { Chart, clock, mw, type Series } from "./charts";

const NAMES: Record<string, string> = {
  simple: "Same hour last week", linear: "Linear regression",
  random_forest: "Random forest", xgboost: "XGBoost",
};
const WEATHER: Record<string, string> = { forecast: "Forecast weather", actual: "Actual weather", none: "No weather" };
const MONTHS: Record<string, string> = { "03": "March", "04": "April", "05": "May", "06": "June" };
const COLORS = ["var(--predicted)", "var(--actual)", "var(--third)", "var(--fourth)"];

const PART_NOTE: Record<string, string> = {
  validation: "Validation year, used to choose the model",
  test: "Test year",
  forecast: "Forecast only, not yet checked against actual demand",
};

const MODEL_AND_SIMPLE: Series[] = [
  { key: "model", name: "Model", color: "var(--predicted)" },
  { key: "simple", name: "Same hour last week", color: "var(--rule)" },
];

/** Loads a path, and loads it again whenever version changes. */
function useData<T>(path: string | null, version = 0) {
  const [state, setState] = useState<{ data?: T; error?: string }>({});
  useEffect(() => {
    if (!path) return;
    let current = true;
    setState((s) => ({ data: s.data }));
    get<T>(path).then(
      (data) => current && setState({ data }),
      (e: Error) => current && setState({ error: e.message }),
    );
    return () => {
      current = false;
    };
  }, [path, version]);
  return state;
}

/** One row per x value, one column per group, for multi-line charts. */
function pivot<T>(rows: T[], x: keyof T, group: keyof T, value: keyof T) {
  const out = new Map<unknown, Record<string, unknown>>();
  for (const row of rows) {
    const at = out.get(row[x]) ?? { [x as string]: row[x] };
    at[String(row[group])] = row[value];
    out.set(row[x], at);
  }
  return [...out.values()];
}

const series = (names: string[], label = (n: string) => n): Series[] =>
  names.map((n, i) => ({ key: n, name: label(n), color: COLORS[i] }));

function shift(day: string, by: number) {
  const date = new Date(`${day}T00:00:00Z`);
  date.setUTCDate(date.getUTCDate() + by);
  return date.toISOString().slice(0, 10);
}

const longDate = (day: string) =>
  new Date(`${day}T00:00:00Z`).toLocaleDateString("en-GB", {
    weekday: "long", day: "numeric", month: "long", year: "numeric", timeZone: "UTC",
  });

function DayView({ day }: { day: Day }) {
  const { predicted_peak: predicted, actual_peak: actual, drivers } = day;
  const ahead = day.part === "forecast";
  const miss = predicted && actual ? predicted.mw - actual.mw : 0;
  return (
    <>
      <section className="hero wide">
        {predicted ? (
          <>
            <p className="note">Forecast peak</p>
            <p className="peak">
              {Math.round(predicted.mw).toLocaleString("en-US")}
              <small>MW</small>
            </p>
            <p>at {clock(predicted.hour)}</p>
            {actual && (
              <p className="note">
                Actual peak {mw(actual.mw)} at {clock(actual.hour)}, {mw(Math.abs(miss))} {miss < 0 ? "under" : "over"}
              </p>
            )}
          </>
        ) : (
          <p>Only {day.scored_hours} of 24 hours could be forecast{ahead ? "" : " and checked"}, so no peak is shown.</p>
        )}
        <p className="note">
          {PART_NOTE[day.part]}
          {day.holiday ? ` · ${day.holiday}` : ""}
        </p>
      </section>

      <section className="card wide">
        <h2>Hour by hour</h2>
        <p className="note">Forecast made at 10:00 the day before. Touch or hover the chart to read a value.</p>
        <Chart
          label={ahead ? "Predicted demand for each hour" : "Predicted and actual demand for each hour"}
          data={day.hours}
          x="hour" xName="Hour"
          format={(h) => clock(Number(h))}
          height={260}
          series={[
            { key: "predicted", name: "Predicted", color: "var(--predicted)" },
            ...(ahead ? [] : [{ key: "actual", name: "Actual", color: "var(--actual)" }]),
            { key: "simple", name: "Same hour last week", color: "var(--rule)", dashed: true },
          ]}
        />
      </section>

      {drivers && (
      <section className="card wide">
        <h2>What drove the {clock(drivers.hour)} forecast</h2>
        <p className="note">How far each group of inputs moved the model from its starting value.</p>
        <div className="driver"><span>Starting value</span><span>{mw(drivers.base)}</span></div>
        {drivers.parts.map((p) => (
          <div className="driver" key={p.name}>
            <span>{p.name}</span>
            <span>{p.mw >= 0 ? "+" : "−"}{mw(Math.abs(p.mw))}</span>
          </div>
        ))}
      </section>
      )}
    </>
  );
}

const POLL_MS = 3000;

/** Starts an update on the server and waits for it. onDone runs once the new forecasts are in place. */
function UpdateButton({ updated, onDone }: { updated?: string; onDone: () => void }) {
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");

  const run = async () => {
    setBusy(true);
    setMessage("Fetching the latest demand and weather. This takes about a minute.");
    try {
      const before = await get<Refresh>("/api/refresh");
      if (before.state !== "running") {
        if (before.wait > 0) {
          // Someone may have updated while this page was open, so show what is there now.
          onDone();
          setMessage(`Updated a moment ago. You can update again in ${Math.ceil(before.wait / 60)} min.`);
          return;
        }
        await get<Refresh>("/api/refresh", "POST");
      }
      let now: Refresh;
      do {
        await new Promise((resolve) => setTimeout(resolve, POLL_MS));
        now = await get<Refresh>("/api/refresh");
      } while (now.state === "running");
      if (now.state !== "done") throw new Error();
      onDone();
      setMessage("Up to date.");
    } catch {
      setMessage("The update did not work, so the earlier forecasts are still shown. Try again in a minute.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="update">
      <button onClick={run} disabled={busy}>{busy ? "Updating…" : "Update forecasts"}</button>
      <p className="note" role="status">{message || (updated ? `Last updated ${updated} IST` : "")}</p>
    </div>
  );
}

export function App() {
  const [version, setVersion] = useState(0);
  const summary = useData<Summary>("/api/summary", version);
  const errors = useData<Errors>("/api/errors", version);
  const analysis = useData<Analysis>("/api/analysis", version);
  const [chosen, setChosen] = useState<string | null>(null);

  const periods = summary.data?.periods ?? [];
  const first = periods.map((p) => p.first).sort()[0];
  const last = summary.data?.forecast?.last ?? periods.map((p) => p.last).sort().at(-1);
  const date = chosen ?? last ?? null;
  const day = useData<Day>(date ? `/api/day/${date}` : null, version);
  const a = analysis.data;
  const newest = periods[0];

  if (summary.error) return <main><p className="card wide">{summary.error}</p></main>;
  if (!date || !first || !last) return <main><p className="wide">Loading…</p></main>;

  return (
    <main>
      <header className="hero wide">
        <h1>Delhi electricity demand</h1>
        <div className="picker">
          <button onClick={() => setChosen(shift(date, -1))} disabled={date <= first} aria-label="Previous day">‹</button>
          <input type="date" aria-label="Date" value={date} min={first} max={last} onChange={(e) => e.target.value && setChosen(e.target.value)} />
          <button onClick={() => setChosen(shift(date, 1))} disabled={date >= last} aria-label="Next day">›</button>
        </div>
        <p>{longDate(date)}</p>
        <UpdateButton
          updated={summary.data?.forecast?.updated}
          onDone={() => {
            setChosen(null); // Back to the newest day.
            setVersion((v) => v + 1);
          }}
        />
      </header>

      {day.error ? (
        <p className="card wide">{day.error}</p>
      ) : (
        day.data && (
          // Until the new date arrives, the old figures are faded so they are not read as its own.
          <div className={day.data.day === date ? "day" : "day stale"} aria-busy={day.data.day !== date}>
            <DayView day={day.data} />
          </div>
        )
      )}

      {newest && (
        <section className="card wide">
          <h2>How accurate it is</h2>
          <p className="note">
            {newest.part === "test" ? "Test year, never used to build the model" : "Validation year, used to choose the model"}
            : {newest.first} to {newest.last}. MAE is the average miss; MAPE is the same as a share of demand.
            {" "}The charts above show {NAMES[summary.data!.model].toLowerCase()}, chosen on the validation year.
          </p>
          <div className="scroll">
            <table>
              <thead>
                <tr><th>Model</th><th>Weather</th><th>MAE (MW)</th><th>MAPE</th><th>Peak miss (MW)</th></tr>
              </thead>
              <tbody>
                {newest.scores.map((s) => (
                  <tr key={s.model + s.weather}>
                    <td>{NAMES[s.model]}</td>
                    <td>{s.model === "simple" ? "Not used" : WEATHER[s.weather]}</td>
                    <td>{Math.round(s.mae_mw)}</td>
                    <td>{s.mape_pct.toFixed(2)}%</td>
                    <td>{Math.round(s.peak_mae_mw)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {errors.data && (
        <>
          <section className="card">
            <h2>Miss by hour of day</h2>
            <p className="note">{errors.data.part === "test" ? "Test year" : "Validation year"}</p>
            <Chart label="Average miss in MW by hour" data={errors.data.by_hour} x="hour" xName="Hour" series={MODEL_AND_SIMPLE} format={(h) => clock(Number(h))} zero />
          </section>
          <section className="card">
            <h2>Miss by season</h2>
            <p className="note">{errors.data.part === "test" ? "Test year" : "Validation year"}</p>
            <Chart label="Average miss in MW by season" data={errors.data.by_season} x="season" xName="Season" series={MODEL_AND_SIMPLE} bars />
          </section>
        </>
      )}

      {(errors.error || analysis.error) && (
        <p className="card wide">Some charts could not be loaded: {errors.error ?? analysis.error}</p>
      )}

      {a && (
        <>
          <section className="card">
            <h2>A day in each season</h2>
            <Chart
              label="Average demand by hour and season"
              data={pivot(a.by_hour_and_season, "hour", "season", "mw")}
              x="hour" xName="Hour"
              format={(h) => clock(Number(h))}
              series={series(["Summer", "Monsoon", "Autumn", "Winter"])}
            />
          </section>
          <section className="card">
            <h2>Weekdays and holidays</h2>
            <Chart
              label="Average demand by hour and type of day"
              data={pivot(a.by_day_type, "hour", "day_type", "mw")}
              x="hour" xName="Hour"
              format={(h) => clock(Number(h))}
              series={series(["Weekday", "Saturday", "Sunday", "Holiday"])}
            />
          </section>
          <section className="card">
            <h2>Demand and temperature</h2>
            <p className="note">Average demand in each 2 °C band.</p>
            <Chart
              label="Average demand by temperature"
              data={a.by_temperature}
              x="temp_from" xName="From"
              format={(t) => `${t} °C`}
              series={[{ key: "mw", name: "Demand", color: "var(--predicted)" }]}
            />
          </section>
          <section className="card">
            <h2>The 2020 lockdown</h2>
            <p className="note">Average demand, March to June.</p>
            <Chart
              label="Average demand March to June in 2019, 2020 and 2021"
              data={pivot(a.lockdown, "month", "year", "mw")}
              x="month" xName="Month"
              format={(m) => MONTHS[String(m)]}
              series={series(["2019", "2020", "2021"])}
              bars
            />
          </section>
          <section className="card wide">
            <h2>Year on year</h2>
            <div className="scroll">
              <table>
                <thead>
                  <tr><th>Year</th><th>Average (MW)</th><th>Highest hour (MW)</th><th>Growth</th><th>Hours present</th></tr>
                </thead>
                <tbody>
                  {a.by_year.map((y) => (
                    <tr key={y.year}>
                      <td>{y.year}</td>
                      <td>{y.mean_mw.toLocaleString("en-US")}</td>
                      <td>{y.peak_mw.toLocaleString("en-US")}</td>
                      <td>{y.growth_pct === null ? "" : `${y.growth_pct}%`}</td>
                      <td>{y.coverage_pct}%</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </>
      )}

      <p className="note wide">
        Demand: Delhi SLDC 5-minute readings, averaged to hourly here. Weather: Open-Meteo (CC BY 4.0).
        This is demand met: load shedding is not added back.
      </p>
    </main>
  );
}
