import { useMemo, useState } from "react";
import { useApp } from "../App";
import { Gantt, type Zoom } from "../components/Gantt";
import { Card, ErrorNote, Loading } from "../components/ui";
import { fmtDate } from "../format";
import type { ScheduleView } from "../types";
import { useLoad } from "../useLoad";

export function filterActivities(view: ScheduleView, opts: { criticalOnly: boolean; query: string; group: string }) {
  const q = opts.query.trim().toLowerCase();
  return view.activities.filter((a) => {
    if (opts.criticalOnly && !a.critical) return false;
    if (opts.group && a.wbs.split(".")[0] !== opts.group) return false;
    if (q && !`${a.id} ${a.name} ${a.trade} ${a.zone}`.toLowerCase().includes(q)) return false;
    return true;
  });
}

const GROUPS: Record<string, string> = {
  "1": "Mobilisation & substructure",
  "2": "Structure",
  "3": "Structural inspections",
  "4": "Blockwork",
  "5": "Facade",
  "6": "MEP first fix",
  "7": "Ceilings",
  "8": "Finishes & joinery",
  "9": "MEP second fix & testing",
  "10": "Roof & plant",
  "11": "Lifts",
  "12": "Commissioning & handover",
  "13": "Completion",
};

export function SchedulePage() {
  const { projectId, params, revisionTick } = useApp();
  const runId = params.run ?? "";
  const [alt, setAlt] = useState(Number(params.alt ?? 0));
  const [zoom, setZoom] = useState<Zoom>("month");
  const [criticalOnly, setCriticalOnly] = useState(false);
  const [showBaseline, setShowBaseline] = useState(true);
  const [showLinks, setShowLinks] = useState(true);
  const [query, setQuery] = useState("");
  const [group, setGroup] = useState("");
  const [selected, setSelected] = useState<string | null>(null);
  const path = `/api/projects/${projectId}/schedule${runId ? `?run_id=${runId}&alternative=${alt}` : ""}`;
  const { data, error, loading } = useLoad<ScheduleView>(path, [revisionTick]);
  const rows = useMemo(() => (data ? filterActivities(data, { criticalOnly, query, group }) : []), [data, criticalOnly, query, group]);
  if (loading && !data) return <Loading />;
  if (error) return <ErrorNote error={error} />;
  if (!data) return null;
  const sel = data.activities.find((a) => a.id === selected);
  const preds = data.dependencies.filter((d) => d.to === selected);
  const succs = data.dependencies.filter((d) => d.from === selected);
  const groups = Array.from(new Set(data.activities.map((a) => a.wbs.split(".")[0] ?? ""))).sort((a, b) => Number(a) - Number(b));
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Schedule</h1>
          <p className="muted">
            Forecast finish {fmtDate(data.forecast_finish)} against contract {fmtDate(data.contract_completion)} · {data.critical_paths.length} critical path
            {data.critical_paths.length === 1 ? "" : "s"} · {data.near_critical.length} near-critical activities (float ≤ 5 working days)
          </p>
        </div>
      </div>
      <Card>
        <div className="toolbar">
          <label>
            Zoom
            <select value={zoom} onChange={(e) => setZoom(e.target.value as Zoom)} aria-label="Zoom">
              <option value="week">Weeks</option>
              <option value="month">Months</option>
              <option value="quarter">Quarters</option>
            </select>
          </label>
          <label>
            Work package
            <select value={group} onChange={(e) => setGroup(e.target.value)} aria-label="Work package">
              <option value="">All</option>
              {groups.map((g) => (
                <option key={g} value={g}>
                  {GROUPS[g] ?? `WBS ${g}`}
                </option>
              ))}
            </select>
          </label>
          <label className="check">
            <input type="checkbox" checked={criticalOnly} onChange={(e) => setCriticalOnly(e.target.checked)} /> Critical only
          </label>
          <label className="check">
            <input type="checkbox" checked={showBaseline} onChange={(e) => setShowBaseline(e.target.checked)} /> Baseline overlay
          </label>
          <label className="check">
            <input type="checkbox" checked={showLinks} onChange={(e) => setShowLinks(e.target.checked)} /> Dependencies
          </label>
          {runId && (
            <label>
              Scenario
              <select value={alt} onChange={(e) => setAlt(Number(e.target.value))} aria-label="Scenario alternative">
                <option value={0}>Least cost for target</option>
                <option value={1}>Maximum recovery within budget</option>
                <option value={2}>Least cost, no budget cap</option>
                <option value={3}>Maximum recovery, no budget cap</option>
              </select>
            </label>
          )}
          <input type="search" placeholder="Search activities" value={query} onChange={(e) => setQuery(e.target.value)} aria-label="Search activities" />
          <span className="muted small">{rows.length} shown</span>
        </div>
        <div className="legend">
          <span className="lg critical" /> critical <span className="lg normal" /> forecast <span className="lg done" /> complete <span className="lg baseline" /> baseline
          {runId && (
            <>
              <span className="lg scenario" /> scenario <span className="lg accelerated" /> accelerated
            </>
          )}
          <span className="lg ms" /> milestone / gate (hollow = pending)
          {!runId && <span className="muted small"> · open a simulation to overlay a scenario</span>}
        </div>
        <Gantt
          activities={rows}
          dependencies={data.dependencies}
          statusDate={data.status_date}
          contractDate={data.contract_completion}
          zoom={zoom}
          showBaseline={showBaseline}
          showScenario={!!runId}
          showLinks={showLinks}
          onSelect={setSelected}
        />
      </Card>
      {sel && (
        <Card title={`${sel.id} · ${sel.name}`} actions={<button className="secondary" onClick={() => setSelected(null)}>Close</button>}>
          <dl className="facts">
            <dt>Forecast</dt>
            <dd>
              {fmtDate(sel.start)} – {fmtDate(sel.finish)}
            </dd>
            <dt>Baseline</dt>
            <dd>
              {fmtDate(sel.baseline_start)} – {fmtDate(sel.baseline_finish)}
            </dd>
            <dt>Total float</dt>
            <dd>{sel.float_wd} working days</dd>
            <dt>State</dt>
            <dd>{sel.state.replace("_", " ")}</dd>
            {sel.gate_status && (
              <>
                <dt>Gate status</dt>
                <dd>{sel.gate_status}</dd>
              </>
            )}
            {sel.scenario_start && (
              <>
                <dt>Scenario</dt>
                <dd>
                  {fmtDate(sel.scenario_start)} – {fmtDate(sel.scenario_finish)} {sel.scenario_mode ? `(mode ${sel.scenario_mode})` : ""}
                </dd>
              </>
            )}
            <dt>Predecessors</dt>
            <dd>{preds.map((p) => `${p.from}${p.lag ? ` +${p.lag}cd` : ""}`).join(", ") || "none"}</dd>
            <dt>Successors</dt>
            <dd>{succs.map((p) => `${p.to}${p.lag ? ` +${p.lag}cd` : ""}`).join(", ") || "none"}</dd>
          </dl>
        </Card>
      )}
    </>
  );
}
