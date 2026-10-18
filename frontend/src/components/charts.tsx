import { Bar, BarChart, CartesianGrid, Cell, LabelList, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

export const STATUS_COLOR: Record<string, string> = {
  APPROVE: "var(--good)", RETURN: "var(--warning)", REFER: "var(--serious)", REJECT: "var(--critical)",
};
export const SERIES = ["var(--series-1)", "var(--series-2)", "var(--series-3)"];

const axis = { stroke: "var(--axis)", fontSize: 11, tickLine: false };
const tooltipStyle = {
  contentStyle: { background: "var(--card)", border: "1px solid var(--line)", borderRadius: 10, fontSize: 12, color: "var(--ink)" },
  labelStyle: { color: "var(--ink)", fontWeight: 600 },
  itemStyle: { color: "var(--ink-2)" },
  cursor: { fill: "var(--hover)" },
};

/** Decision mix: one bar per outcome, status colours, value labels (identity never by colour alone). */
export function DecisionBars({ data }: { data: { decision: string; label: string; count: number }[] }) {
  return (
    <ResponsiveContainer width="100%" height={220}>
      <BarChart data={data} layout="vertical" margin={{ left: 10, right: 40, top: 4, bottom: 4 }} barCategoryGap={10}>
        <CartesianGrid horizontal={false} stroke="var(--grid)" strokeDasharray="0" />
        <XAxis type="number" allowDecimals={false} {...axis} />
        <YAxis type="category" dataKey="label" width={92} {...axis} />
        <Tooltip {...tooltipStyle} />
        <Bar dataKey="count" name="Applications" radius={[0, 4, 4, 0]} stroke="var(--card)" strokeWidth={2}>
          {data.map((d) => <Cell key={d.decision} fill={STATUS_COLOR[d.decision]} />)}
          <LabelList dataKey="count" position="right" fill="var(--ink-2)" fontSize={12} />
        </Bar>
      </BarChart>
    </ResponsiveContainer>
  );
}

/** Daily volume stacked by decision (status palette + legend). */
export function DailyStack({ data }: { data: any[] }) {
  return (
    <ResponsiveContainer width="100%" height={260}>
      <BarChart data={data} margin={{ left: -10, right: 10, top: 10, bottom: 0 }} barCategoryGap="25%">
        <CartesianGrid vertical={false} stroke="var(--grid)" />
        <XAxis dataKey="day" {...axis} />
        <YAxis allowDecimals={false} {...axis} />
        <Tooltip {...tooltipStyle} />
        <Legend wrapperStyle={{ fontSize: 12, color: "var(--ink-2)" }} iconType="square" />
        {(["approve", "return", "refer", "reject"] as const).map((k, i, arr) => (
          <Bar key={k} dataKey={k} name={k.toUpperCase()} stackId="d" fill={STATUS_COLOR[k.toUpperCase()]} stroke="var(--card)" strokeWidth={2}
               radius={i === arr.length - 1 ? [4, 4, 0, 0] : [0, 0, 0, 0]} />
        ))}
      </BarChart>
    </ResponsiveContainer>
  );
}

/** Single-measure bar chart (one series colour; the title names it). */
export function SimpleBars({ data, x, y, height = 240, format, vertical = false }: {
  data: any[]; x: string; y: string; height?: number; format?: (v: number) => string; vertical?: boolean;
}) {
  if (vertical) {
    return (
      <ResponsiveContainer width="100%" height={height}>
        <BarChart data={data} layout="vertical" margin={{ left: 10, right: 46, top: 4, bottom: 4 }} barCategoryGap={8}>
          <CartesianGrid horizontal={false} stroke="var(--grid)" />
          <XAxis type="number" {...axis} tickFormatter={format} />
          <YAxis type="category" dataKey={x} width={96} {...axis} />
          <Tooltip {...tooltipStyle} formatter={(v: any) => (format ? format(v) : v)} />
          <Bar dataKey={y} fill="var(--series-1)" radius={[0, 4, 4, 0]} stroke="var(--card)" strokeWidth={2}>
            <LabelList dataKey={y} position="right" fill="var(--ink-2)" fontSize={11} formatter={(v: any) => (format ? format(v) : v)} />
          </Bar>
        </BarChart>
      </ResponsiveContainer>
    );
  }
  return (
    <ResponsiveContainer width="100%" height={height}>
      <BarChart data={data} margin={{ left: -10, right: 10, top: 18, bottom: 0 }} barCategoryGap="30%">
        <CartesianGrid vertical={false} stroke="var(--grid)" />
        <XAxis dataKey={x} {...axis} />
        <YAxis {...axis} tickFormatter={format} />
        <Tooltip {...tooltipStyle} formatter={(v: any) => (format ? format(v) : v)} />
        <Bar dataKey={y} fill="var(--series-1)" radius={[4, 4, 0, 0]} stroke="var(--card)" strokeWidth={2}>
          <LabelList dataKey={y} position="top" fill="var(--ink-2)" fontSize={11} formatter={(v: any) => (format ? format(v) : v)} />
        </Bar>
      </BarChart>
    </ResponsiveContainer>
  );
}
