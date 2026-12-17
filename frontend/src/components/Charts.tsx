import { fmtAed } from "../format";

export interface CostPoint {
  label: string;
  days: number;
  cost: number;
  kind: "alternative" | "lever" | "unchanged";
  approved: boolean;
}

/** Cost against recovered days. Budget is a horizontal reference line. */
export function CostRecoveryChart({ points, budget, target }: { points: CostPoint[]; budget: number; target: number }) {
  const W = 560;
  const H = 260;
  const m = { l: 74, r: 16, t: 14, b: 38 };
  const maxDays = Math.max(target + 2, ...points.map((p) => p.days), 1);
  const maxCost = Math.max(budget * 1.15, ...points.map((p) => p.cost), 1);
  const x = (d: number) => m.l + (d / maxDays) * (W - m.l - m.r);
  const y = (c: number) => H - m.b - (c / maxCost) * (H - m.t - m.b);
  const yTicks = [0, 0.25, 0.5, 0.75, 1].map((f) => Math.round((maxCost * f) / 1000) * 1000);
  const xTicks = Array.from({ length: maxDays + 1 }, (_, i) => i).filter((d) => maxDays <= 20 || d % 2 === 0);
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="chart" role="img" aria-label="Cost against recovered days">
      {yTicks.map((c) => (
        <g key={`y${c}`}>
          <line x1={m.l} x2={W - m.r} y1={y(c)} y2={y(c)} className="grid" />
          <text x={m.l - 6} y={y(c) + 4} textAnchor="end" className="tick">
            {c >= 1000 ? `${Math.round(c / 1000)}k` : c}
          </text>
        </g>
      ))}
      {xTicks.map((d) => (
        <text key={`x${d}`} x={x(d)} y={H - m.b + 16} textAnchor="middle" className="tick">
          {d}
        </text>
      ))}
      <text x={(m.l + W - m.r) / 2} y={H - 4} textAnchor="middle" className="axis-label">
        Recovered calendar days
      </text>
      <text x={14} y={(H - m.b) / 2} transform={`rotate(-90 14 ${(H - m.b) / 2})`} textAnchor="middle" className="axis-label">
        Incremental cost (AED)
      </text>
      <line x1={m.l} x2={W - m.r} y1={y(budget)} y2={y(budget)} className="budget-line" />
      <text x={W - m.r} y={y(budget) - 5} textAnchor="end" className="line-label">
        Budget {fmtAed(budget)}
      </text>
      <line x1={x(target)} x2={x(target)} y1={m.t} y2={H - m.b} className="target-line" />
      <text x={x(target) + 4} y={m.t + 10} className="line-label">
        Target {target} d
      </text>
      {points.map((p) => (
        <g key={`${p.kind}-${p.label}`}>
          <title>{`${p.label}: ${p.days} days, ${fmtAed(p.cost)}${p.approved ? "" : " (not approved)"}`}</title>
          {p.kind === "lever" ? (
            <rect x={x(p.days) - 5} y={y(p.cost) - 5} width={10} height={10} className="pt lever" />
          ) : (
            <circle cx={x(p.days)} cy={y(p.cost)} r={7} className={`pt ${p.kind} ${p.approved ? "approved" : "unapproved"}`} />
          )}
        </g>
      ))}
    </svg>
  );
}

/** Resource utilisation by week; cells above 100% are capacity breaches. */
export function Heatmap({ rows, weeks }: { rows: { id: string; label: string; values: Record<string, number> }[]; weeks: string[] }) {
  const cell = 16;
  const labelW = 210;
  const W = labelW + weeks.length * cell + 10;
  const H = 30 + rows.length * cell;
  const tone = (v: number) => (v <= 0 ? "u0" : v < 0.5 ? "u1" : v < 0.8 ? "u2" : v <= 1 ? "u3" : "u4");
  return (
    <div className="heatmap-wrap">
      <svg width={W} height={H} className="heatmap" role="img" aria-label="Weekly resource utilisation">
        {weeks.map((w, i) =>
          i % 4 === 0 ? (
            <text key={w} x={labelW + i * cell} y={14} className="tick">
              {w.slice(2, 7)}
            </text>
          ) : null,
        )}
        {rows.map((r, ri) => (
          <g key={r.id} transform={`translate(0, ${24 + ri * cell})`}>
            <text x={4} y={12} className="label">
              {r.label.length > 30 ? `${r.label.slice(0, 29)}…` : r.label}
            </text>
            {weeks.map((w, wi) => {
              const v = r.values[w] ?? 0;
              return (
                <rect key={w} x={labelW + wi * cell} y={0} width={cell - 2} height={cell - 2} className={`hm ${tone(v)}`} data-testid={`hm-${r.id}-${w}`}>
                  <title>{`${r.label}, week of ${w}: ${Math.round(v * 100)}% of capacity`}</title>
                </rect>
              );
            })}
          </g>
        ))}
      </svg>
    </div>
  );
}
