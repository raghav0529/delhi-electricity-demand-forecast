export type Score = {
  model: string; weather: string; mae_mw: number; mape_pct: number;
  peak_mae_mw: number; peak_hour_mae: number; full_days: number; hours: number;
};
export type Period = { part: "test" | "validation"; first: string; last: string; scores: Score[] };
export type Summary = { model: string; periods: Period[]; forecast: { first: string; last: string; updated: string } | null };
export type Refresh = { state: "idle" | "running" | "done" | "failed"; wait: number };
export type Day = {
  day: string; part: string; scored_hours: number; complete: boolean; holiday: string | null;
  hours: { hour: number; actual: number | null; predicted: number | null; simple: number | null }[];
  predicted_peak: { hour: number; mw: number } | null;
  actual_peak: { hour: number; mw: number } | null;
  drivers: { hour: number; base: number; parts: { name: string; mw: number }[] } | null;
};
export type Errors = {
  part: string;
  by_hour: { hour: number; model: number; simple: number }[];
  by_season: { season: string; model: number; simple: number }[];
};
export type Analysis = {
  by_hour_and_season: { season: string; hour: number; mw: number }[];
  by_day_type: { day_type: string; hour: number; mw: number }[];
  by_temperature: { temp_from: number; mw: number; hours: number }[];
  by_year: { year: string; mean_mw: number; peak_mw: number; growth_pct: number | null; coverage_pct: number }[];
  lockdown: { year: string; month: string; mw: number }[];
};

export async function get<T>(path: string, method = "GET"): Promise<T> {
  const response = await fetch(path, { method });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(body?.detail ?? `Request failed (${response.status})`);
  }
  return response.json() as Promise<T>;
}
