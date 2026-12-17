import { useEffect, useMemo, useRef, useState } from "react";
import { addDays, daysBetween, fmtDate, parseDate } from "../format";
import type { ScheduleActivity } from "../types";

export type Zoom = "week" | "month" | "quarter";
export const PX_PER_DAY: Record<Zoom, number> = { week: 18, month: 5, quarter: 2 };

const ROW_H = 22;
const LABEL_W = 260;
const HEADER_H = 34;

export interface GanttProps {
  activities: ScheduleActivity[];
  dependencies: { from: string; to: string; lag: number }[];
  statusDate: string;
  contractDate: string;
  zoom: Zoom;
  showBaseline: boolean;
  showScenario: boolean;
  showLinks: boolean;
  onSelect?: (id: string) => void;
}

export interface Scale {
  start: string;
  end: string;
  px: number;
  x: (iso: string) => number;
  width: number;
}

export function buildScale(activities: ScheduleActivity[], extra: string[], zoom: Zoom): Scale {
  const dates: string[] = [...extra];
  for (const a of activities) {
    dates.push(a.start, a.finish);
    if (a.baseline_start) dates.push(a.baseline_start);
    if (a.baseline_finish) dates.push(a.baseline_finish);
    if (a.scenario_start) dates.push(a.scenario_start);
    if (a.scenario_finish) dates.push(a.scenario_finish);
  }
  const sorted = dates.filter(Boolean).sort();
  const first = sorted[0] ?? extra[0] ?? "2026-01-01";
  const last = sorted[sorted.length - 1] ?? first;
  const start = addDays(first, -7);
  const end = addDays(last, 14);
  const px = PX_PER_DAY[zoom];
  return { start, end, px, x: (iso: string) => daysBetween(start, iso) * px, width: (daysBetween(start, end) + 1) * px };
}

function ticks(scale: Scale, zoom: Zoom): { x: number; label: string }[] {
  const out: { x: number; label: string }[] = [];
  const startMs = parseDate(scale.start);
  const d = new Date(startMs);
  if (zoom === "week") {
    const offset = (8 - d.getUTCDay()) % 7;
    for (let iso = addDays(scale.start, offset); iso <= scale.end; iso = addDays(iso, 7)) out.push({ x: scale.x(iso), label: iso.slice(5) });
  } else {
    const step = zoom === "month" ? 1 : 3;
    let y = d.getUTCFullYear();
    let m = d.getUTCMonth() + 1;
    for (;;) {
      m += 1;
      if (m > 12) {
        m = 1;
        y += 1;
      }
      if ((m - 1) % step !== 0) continue;
      const iso = `${y}-${String(m).padStart(2, "0")}-01`;
      if (iso > scale.end) break;
      out.push({ x: scale.x(iso), label: new Date(parseDate(iso)).toLocaleDateString("en-GB", { month: "short", year: "2-digit", timeZone: "UTC" }) });
    }
  }
  return out;
}

export function Gantt(props: GanttProps) {
  const { activities, dependencies, statusDate, contractDate, zoom, showBaseline, showScenario, showLinks, onSelect } = props;
  const [hover, setHover] = useState<string | null>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const scale = useMemo(() => buildScale(activities, [statusDate, contractDate], zoom), [activities, statusDate, contractDate, zoom]);
  const rowOf = useMemo(() => new Map(activities.map((a, i) => [a.id, i])), [activities]);
  const height = HEADER_H + activities.length * ROW_H + 8;
  const tickList = useMemo(() => ticks(scale, zoom), [scale, zoom]);
  const barEnd = (finish: string) => scale.x(finish) + scale.px;

  const statusX = scale.x(statusDate);
  useEffect(() => {
    // open on the status date rather than the project start
    if (scrollRef.current) scrollRef.current.scrollLeft = Math.max(0, statusX - 240);
  }, [statusX]);

  const links = showLinks
    ? dependencies.filter((l) => rowOf.has(l.from) && rowOf.has(l.to)).slice(0, 600)
    : [];

  return (
    <div className="gantt" role="figure" aria-label="Schedule Gantt chart">
      <div className="gantt-labels" style={{ width: LABEL_W }}>
        <svg width={LABEL_W} height={height}>
          <text x={8} y={22} className="gantt-head">Activity</text>
          {activities.map((a, i) => (
            <g key={a.id} transform={`translate(0, ${HEADER_H + i * ROW_H})`} onClick={() => onSelect?.(a.id)} className="gantt-label-row">
              <rect width={LABEL_W} height={ROW_H} className={i % 2 ? "row-odd" : "row-even"} />
              <text x={8} y={15} className={a.critical ? "label critical" : "label"}>
                <tspan className="label-id">{a.id}</tspan> {a.name.length > 30 ? `${a.name.slice(0, 29)}…` : a.name}
              </text>
            </g>
          ))}
        </svg>
      </div>
      <div className="gantt-scroll" ref={scrollRef}>
        <svg width={scale.width} height={height} data-testid="gantt-canvas">
          <defs>
            <marker id="arrow" viewBox="0 0 6 6" refX="5" refY="3" markerWidth="5" markerHeight="5" orient="auto">
              <path d="M0,0 L6,3 L0,6 z" className="arrow-head" />
            </marker>
          </defs>
          {tickList.map((t) => (
            <g key={t.x}>
              <line x1={t.x} x2={t.x} y1={HEADER_H - 6} y2={height} className="grid" />
              <text x={t.x + 3} y={20} className="tick">{t.label}</text>
            </g>
          ))}
          {activities.map((a, i) => (
            <rect key={`bg-${a.id}`} x={0} y={HEADER_H + i * ROW_H} width={scale.width} height={ROW_H} className={i % 2 ? "row-odd" : "row-even"} />
          ))}
          {links.map((l) => {
            const fi = rowOf.get(l.from) ?? 0;
            const ti = rowOf.get(l.to) ?? 0;
            const from = activities[fi];
            const to = activities[ti];
            if (!from || !to) return null;
            const x1 = barEnd(from.finish);
            const y1 = HEADER_H + fi * ROW_H + ROW_H / 2;
            const x2 = scale.x(to.start);
            const y2 = HEADER_H + ti * ROW_H + ROW_H / 2;
            const mid = Math.max(x1 + 4, Math.min(x2 - 4, x1 + 8));
            return <path key={`${l.from}-${l.to}`} d={`M${x1},${y1} H${mid} V${y2} H${x2}`} className={from.critical && to.critical ? "link critical" : "link"} markerEnd="url(#arrow)" />;
          })}
          {activities.map((a, i) => {
            const y = HEADER_H + i * ROW_H;
            const isMilestone = a.kind === "milestone" || a.kind === "gate";
            const title = `${a.id} ${a.name}\nForecast ${fmtDate(a.start)} – ${fmtDate(a.finish)}\nFloat ${a.float_wd} wd${a.baseline_start ? `\nBaseline ${fmtDate(a.baseline_start)} – ${fmtDate(a.baseline_finish)}` : ""}${a.scenario_start ? `\nScenario ${fmtDate(a.scenario_start)} – ${fmtDate(a.scenario_finish)}${a.scenario_mode ? ` (${a.scenario_mode})` : ""}` : ""}${a.gate_status ? `\nGate: ${a.gate_status}` : ""}`;
            return (
              <g key={a.id} onMouseEnter={() => setHover(a.id)} onMouseLeave={() => setHover(null)} onClick={() => onSelect?.(a.id)} data-testid={`bar-${a.id}`}>
                <title>{title}</title>
                {showBaseline && a.baseline_start && a.baseline_finish && !isMilestone && (
                  <rect x={scale.x(a.baseline_start)} y={y + 15} width={Math.max(2, barEnd(a.baseline_finish) - scale.x(a.baseline_start))} height={4} className="bar baseline" />
                )}
                {isMilestone ? (
                  <path d={diamond(scale.x(a.start) + scale.px / 2, y + 9, 6)} className={`milestone ${a.critical ? "critical" : ""} ${a.gate_status && a.gate_status !== "passed" ? "pending" : ""}`} />
                ) : (
                  <rect
                    x={scale.x(a.start)}
                    y={y + 4}
                    width={Math.max(2, barEnd(a.finish) - scale.x(a.start))}
                    height={showScenario && a.scenario_start ? 6 : 10}
                    rx={2}
                    className={`bar ${a.state === "completed" ? "done" : a.critical ? "critical" : "normal"} ${hover === a.id ? "hover" : ""}`}
                  />
                )}
                {showScenario && a.scenario_start && a.scenario_finish && !isMilestone && (
                  <rect x={scale.x(a.scenario_start)} y={y + 11} width={Math.max(2, barEnd(a.scenario_finish) - scale.x(a.scenario_start))} height={5} rx={1} className={`bar scenario ${a.scenario_mode ? "accelerated" : ""}`} />
                )}
              </g>
            );
          })}
          <line x1={scale.x(statusDate)} x2={scale.x(statusDate)} y1={HEADER_H - 8} y2={height} className="status-line" />
          <text x={scale.x(statusDate) + 3} y={HEADER_H - 2} className="line-label">Status date</text>
          <line x1={scale.x(contractDate) + scale.px} x2={scale.x(contractDate) + scale.px} y1={HEADER_H - 8} y2={height} className="contract-line" />
          <text x={scale.x(contractDate) + scale.px + 3} y={HEADER_H - 2} className="line-label contract">Contract</text>
        </svg>
      </div>
    </div>
  );
}

function diamond(cx: number, cy: number, r: number): string {
  return `M${cx},${cy - r} L${cx + r},${cy} L${cx},${cy + r} L${cx - r},${cy} Z`;
}
