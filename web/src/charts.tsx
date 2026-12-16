import {
  Bar, BarChart, CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from "recharts";

export type Series = { key: string; name: string; color: string; dashed?: boolean };

export const mw = (value: number) => `${Math.round(value).toLocaleString("en-US")} MW`;
export const clock = (hour: number) => `${String(hour).padStart(2, "0")}:00`;

const tick = { fill: "var(--muted)", fontSize: 12 };

type Props = {
  data: object[];
  x: string;
  xName: string;
  series: Series[];
  label: string;
  format?: (value: number | string) => string;
  height?: number;
  bars?: boolean;
  zero?: boolean;
};

export function Chart({ data, x, xName, series, label, format = String, height = 220, bars, zero }: Props) {
  const Frame = bars ? BarChart : LineChart;
  return (
    <figure style={{ margin: 0 }} aria-label={label}>
      {series.length > 1 && (
        <div className="legend">
          {series.map((s) => (
            <span key={s.key}>
              <i style={{ background: s.color }} />
              {s.name}
            </span>
          ))}
        </div>
      )}
      <div className="unit">MW</div>
      <div className="chart">
        <ResponsiveContainer width="100%" height={height}>
          <Frame data={data} margin={{ top: 8, right: 8, bottom: 0, left: 0 }} barGap={2}>
            <CartesianGrid stroke="var(--line)" vertical={false} />
            <XAxis dataKey={x} tick={tick} tickFormatter={format} minTickGap={16} stroke="var(--line)" />
            <YAxis
              tick={tick}
              width={44}
              axisLine={false}
              tickLine={false}
              domain={bars || zero ? [0, "auto"] : ["auto", "auto"]}
              tickFormatter={(v: number) => v.toLocaleString("en-US")}
            />
            <Tooltip
              isAnimationActive={false}
              cursor={bars ? { fill: "var(--line)" } : { stroke: "var(--muted)" }}
              content={({ active, payload, label: at }) =>
                active && payload?.length ? (
                  <div className="tip">
                    <strong>{format(at as number | string)}</strong>
                    {payload.filter((p) => p.value != null).map((p) => (
                      <div key={String(p.dataKey)}>
                        {p.name}: {mw(Number(p.value))}
                      </div>
                    ))}
                  </div>
                ) : null
              }
            />
            {series.map((s) =>
              bars ? (
                <Bar key={s.key} dataKey={s.key} name={s.name} fill={s.color} radius={[4, 4, 0, 0]} isAnimationActive={false} />
              ) : (
                <Line
                  key={s.key}
                  dataKey={s.key}
                  name={s.name}
                  stroke={s.color}
                  strokeWidth={2}
                  strokeDasharray={s.dashed ? "5 4" : undefined}
                  dot={false}
                  activeDot={{ r: 5 }}
                  isAnimationActive={false}
                />
              ),
            )}
          </Frame>
        </ResponsiveContainer>
      </div>
      <details>
        <summary>Show as a table</summary>
        <div className="scroll">
          <table>
            <thead>
              <tr>
                <th>{xName}</th>
                {series.map((s) => <th key={s.key}>{s.name}</th>)}
              </tr>
            </thead>
            <tbody>
              {(data as Record<string, number | string | null>[]).map((row) => (
                <tr key={String(row[x])}>
                  <td>{format(row[x] as number | string)}</td>
                  {series.map((s) => (
                    <td key={s.key}>
                      {row[s.key] == null ? "missing" : Math.round(Number(row[s.key])).toLocaleString("en-US")}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </figure>
  );
}
