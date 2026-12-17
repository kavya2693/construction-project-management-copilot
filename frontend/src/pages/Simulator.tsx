import { useEffect, useMemo, useState } from "react";
import { api, ApiError, newIdempotencyKey } from "../api";
import { useApp } from "../App";
import { CostRecoveryChart, type CostPoint } from "../components/Charts";
import { Badge, Card, ErrorNote } from "../components/ui";
import { fmtAed, fmtDate } from "../format";
import type { Alternative, Overview, Run, Scenario } from "../types";
import { useLoad, usePoll } from "../useLoad";

interface Shift {
  order_id: string;
  days: number;
}

interface Form {
  target: number;
  budget: string;
  shifts: Shift[];
  levers: boolean;
}

export const PRESETS: { label: string; form: Partial<Form> }[] = [
  { label: "Director's question", form: { target: 12, budget: "250000", shifts: [] } },
  { label: "Budget AED 150,000", form: { target: 12, budget: "150000", shifts: [] } },
  { label: "Lift ETA +7 days", form: { target: 12, budget: "250000", shifts: [{ order_id: "PO-LIFT-T1", days: 7 }] } },
  { label: "AED 150,000 and lift +7", form: { target: 12, budget: "150000", shifts: [{ order_id: "PO-LIFT-T1", days: 7 }] } },
  { label: "Recover all 18 days", form: { target: 18, budget: "250000", shifts: [] } },
];

export function pointsFor(run: Run): CostPoint[] {
  const r = run.result;
  const pts: CostPoint[] = [];
  for (const a of r.alternatives ?? []) {
    if (a.feasible && a.recovery_days !== undefined && a.cost_aed) pts.push({ label: a.label, days: a.recovery_days, cost: Number(a.cost_aed), kind: "alternative", approved: a.approved });
  }
  for (const l of r.lever_analysis ?? []) {
    if (l.recovery_days !== undefined && l.cost_aed) pts.push({ label: `${l.label} only`, days: l.recovery_days, cost: Number(l.cost_aed), kind: "lever", approved: true });
  }
  return pts;
}

export function SimulatorPage() {
  const { projectId, params, role, bump, go } = useApp();
  const overview = useLoad<Overview>(`/api/projects/${projectId}/overview`);
  const runs = useLoad<{ run_id: string; status: string; revision: number; request: Record<string, unknown>; created_at: string }[]>(`/api/projects/${projectId}/simulations`);
  const scenarios = useLoad<Scenario[]>(`/api/projects/${projectId}/scenarios`);
  const [form, setForm] = useState<Form>({ target: 12, budget: "", shifts: [], levers: true });
  const [runId, setRunId] = useState<string | null>(params.run ?? null);
  const [selected, setSelected] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [compareIds, setCompareIds] = useState<string[]>([]);
  const [elapsed, setElapsed] = useState(0);
  const { data: run, error: pollError } = usePoll<Run>(runId ? `/api/projects/${projectId}/simulations/${runId}` : null, (d) => d.status !== "running");
  const canSimulate = role !== "viewer";

  useEffect(() => {
    if (run?.status !== "running") return;
    const t0 = Date.now();
    const timer = setInterval(() => setElapsed(Math.round((Date.now() - t0) / 1000)), 1000);
    return () => clearInterval(timer);
  }, [run?.status]);

  useEffect(() => {
    if (run && run.status !== "running") {
      runs.reload();
      bump();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [run?.status]);

  const start = async () => {
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      const body = {
        target_recovery_days: form.target,
        budget_aed: form.budget || null,
        delivery_shifts: form.shifts.filter((s) => s.order_id && s.days),
        include_levers: form.levers,
      };
      const res = await api.post<{ run_id: string; cached: boolean }>(`/api/projects/${projectId}/simulations`, body);
      setRunId(res.run_id);
      setSelected(0);
      setElapsed(0);
      if (res.cached) setMessage("Same inputs as an earlier run on this revision: showing the stored result.");
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  };

  const save = async (index: number) => {
    if (!run) return;
    setError(null);
    try {
      const sc = await api.post<Scenario>(`/api/projects/${projectId}/scenarios`, { run_id: run.run_id, alternative_index: index });
      setMessage(`Saved as scenario ${sc.scenario_id.slice(0, 8)} (version ${sc.version}).`);
      scenarios.reload();
    } catch (e) {
      setError(e);
    }
  };

  const submit = async (sc: Scenario) => {
    setError(null);
    try {
      await api.post(`/api/projects/${projectId}/reviews`, { scenario_id: sc.scenario_id }, { "Idempotency-Key": newIdempotencyKey() });
      setMessage(`Submitted "${sc.label}" for review.`);
      go("reviews");
    } catch (e) {
      setError(e);
    }
  };

  const r = run?.result;
  const alts = r?.alternatives ?? [];
  const alt: Alternative | undefined = alts[selected];
  const points = useMemo(() => (run && run.status === "complete" ? pointsFor(run) : []), [run]);
  const compareRows = (scenarios.data ?? []).filter((s) => compareIds.includes(s.scenario_id));

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Schedule optimisation</h1>
          <p className="muted">Each run solves the unchanged forecast and four recovery objectives with the CP-SAT optimiser, then replays every plan through an independent validator.</p>
        </div>
      </div>
      <Card title="Inputs">
        <div className="presets">
          {PRESETS.map((p) => (
            <button key={p.label} className="secondary" onClick={() => setForm((f) => ({ ...f, ...p.form, shifts: p.form.shifts ?? [] }))}>
              {p.label}
            </button>
          ))}
        </div>
        <div className="form-grid">
          <label>
            Target recovery (calendar days)
            <input type="number" min={1} max={120} value={form.target} onChange={(e) => setForm({ ...form, target: Number(e.target.value) })} aria-label="Target recovery days" />
          </label>
          <label>
            Recovery budget (AED)
            <input inputMode="decimal" value={form.budget} placeholder={overview.data ? `${overview.data.recovery_budget_aed} (approved)` : ""} onChange={(e) => setForm({ ...form, budget: e.target.value.replace(/[^\d.]/g, "") })} aria-label="Budget AED" />
          </label>
          <div className="shifts">
            <span className="field-label">Delivery date changes</span>
            {form.shifts.map((s, i) => (
              <div key={i} className="row">
                <input value={s.order_id} onChange={(e) => setForm({ ...form, shifts: form.shifts.map((x, j) => (j === i ? { ...x, order_id: e.target.value } : x)) })} aria-label="Order id" />
                <input
                  type="number"
                  value={s.days}
                  onChange={(e) => setForm({ ...form, shifts: form.shifts.map((x, j) => (j === i ? { ...x, days: Number(e.target.value) } : x)) })}
                  aria-label="Days added"
                />
                <span className="muted small">calendar days</span>
                <button className="link" onClick={() => setForm({ ...form, shifts: form.shifts.filter((_, j) => j !== i) })}>
                  remove
                </button>
              </div>
            ))}
            <button className="link" onClick={() => setForm({ ...form, shifts: [...form.shifts, { order_id: "PO-LIFT-T1", days: 7 }] })}>
              + add delivery change
            </button>
          </div>
          <label className="check">
            <input type="checkbox" checked={form.levers} onChange={(e) => setForm({ ...form, levers: e.target.checked })} /> Test each option type on its own
          </label>
        </div>
        <div className="row">
          <button onClick={start} disabled={busy || !canSimulate || run?.status === "running"}>
            {run?.status === "running" ? `Solving… ${elapsed}s` : "Run analysis"}
          </button>
          {!canSimulate && <span className="muted small">Viewers cannot start simulations.</span>}
          <span className="muted small">A run usually takes 60–90 seconds. No AI model is called.</span>
        </div>
        {message && <div className="note">{message}</div>}
        <ErrorNote error={error instanceof ApiError ? error : error ? String(error) : null} />
        <ErrorNote error={pollError} />
      </Card>

      {run && run.status === "running" && <div className="note">Solving on input revision {run.revision}…</div>}
      {run && run.status !== "running" && r && (
        <>
          {run.stale && <div className="note warn">This run used input revision {run.revision}, which has since been superseded. Re-run before saving or submitting.</div>}
          {r.status !== "ok" && <div className="note bad">{r.error ?? r.status}</div>}
          {r.target_outcome && (
            <Card title="Answer">
              <div className="answer">
                <Badge status={r.target_outcome.achievable_within_budget ? "feasible" : r.target_outcome.status}>
                  {r.target_outcome.achievable_within_budget ? "Achievable within budget" : r.target_outcome.status === "unknown" ? "Not resolved in time limit" : "Not achievable within budget"}
                </Badge>
                <p className="answer-text">{r.target_outcome.statement}</p>
                <p className="muted small">
                  Unchanged forecast with crews, equipment and deliveries: {fmtDate(r.resource_forecast_finish)} ({r.forecast_variance_days} calendar days late). Target finish {fmtDate(r.target_finish)} · budget {fmtAed(r.budget_aed)}
                  {r.overrides && Object.keys(r.overrides.delivery_shift_days).length > 0 && ` · delivery changes ${Object.entries(r.overrides.delivery_shift_days).map(([k, v]) => `${k} ${v > 0 ? "+" : ""}${v} d`).join(", ")}`}
                </p>
                {r.unknown_note && <p className="note warn">{r.unknown_note}</p>}
              </div>
            </Card>
          )}
          <div className="grid2">
            <Card title="Alternatives">
              <table>
                <thead>
                  <tr>
                    <th>Objective</th>
                    <th>Status</th>
                    <th className="num">Recovery</th>
                    <th className="num">Residual delay</th>
                    <th className="num">Cost</th>
                    <th />
                  </tr>
                </thead>
                <tbody>
                  {alts.map((a, i) => (
                    <tr key={a.label} className={i === selected ? "selected" : ""} onClick={() => setSelected(i)}>
                      <td>
                        {a.label}
                        <div className="small">{a.feasible ? <Badge status={a.approved ? "approved" : "stale"}>{a.approval_label}</Badge> : <span className="muted">{a.message || a.note || "no plan"}</span>}</div>
                      </td>
                      <td>
                        <Badge status={a.status} />
                      </td>
                      <td className="num">{a.recovery_days ?? "-"}</td>
                      <td className="num">{a.residual_delay_days ?? "-"}</td>
                      <td className="num">{fmtAed(a.cost_aed)}</td>
                      <td>
                        {a.feasible && canSimulate && !run.stale && (
                          <button
                            className="link"
                            onClick={(e) => {
                              e.stopPropagation();
                              void save(i);
                            }}
                          >
                            Save
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </Card>
            <Card title="Cost against recovered days">
              <CostRecoveryChart points={points} budget={Number(r.budget_aed ?? 0)} target={r.target_recovery_days ?? form.target} />
              <div className="legend">
                <span className="lg pt-approved" /> within budget <span className="lg pt-unapproved" /> over budget (unapproved) <span className="lg pt-lever" /> one option type alone
              </div>
            </Card>
          </div>
          {alt && alt.feasible && (
            <Card title={`Plan: ${alt.label}`} actions={<button className="secondary" onClick={() => go("schedule", { run: run.run_id, alt: String(selected) })}>View on Gantt</button>}>
              <div className="grid2">
                <div>
                  <h3>Interventions</h3>
                  {alt.interventions?.length ? (
                    <ul className="plain">
                      {alt.interventions.map((it) => (
                        <li key={it.id}>
                          <span className="tag">{it.kind}</span> {it.label}
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <p className="muted">None.</p>
                  )}
                  <h3>Controlling constraint</h3>
                  <p>{alt.controlling?.summary}</p>
                  {alt.tie_break_note && <p className="muted small">{alt.tie_break_note}</p>}
                  <h3>Validation</h3>
                  <p>
                    {alt.validated ? <Badge status="passed">independent validator passed</Badge> : <Badge status="rejected">validator rejected</Badge>}{" "}
                    {alt.validation?.conditional_gates?.length ? <span className="muted small">Conditional on pending gates: {alt.validation.conditional_gates.join(", ")}</span> : null}
                  </p>
                </div>
                <div>
                  <h3>Incremental cost</h3>
                  <table>
                    <thead>
                      <tr>
                        <th>Source</th>
                        <th>Basis</th>
                        <th className="num">AED</th>
                      </tr>
                    </thead>
                    <tbody>
                      {alt.cost_lines?.map((c, i) => (
                        <tr key={`${c.source}-${c.kind}-${i}`}>
                          <td>
                            {c.source} <span className="muted small">{c.kind.replace("_", " ")}</span>
                          </td>
                          <td className="small">{c.basis}</td>
                          <td className="num">{(c.fils / 100).toLocaleString("en-US")}</td>
                        </tr>
                      ))}
                      <tr className="total">
                        <td colSpan={2}>Total</td>
                        <td className="num">{fmtAed(alt.cost_aed)}</td>
                      </tr>
                    </tbody>
                  </table>
                </div>
              </div>
            </Card>
          )}
          {(r.lever_analysis?.length || r.infeasibility) && (
            <Card title="Rejected and partial strategies">
              {r.lever_analysis && r.lever_analysis.length > 0 && (
                <table>
                  <thead>
                    <tr>
                      <th>Option type used on its own</th>
                      <th className="num">Recovery</th>
                      <th className="num">Cost</th>
                      <th>Assessment</th>
                    </tr>
                  </thead>
                  <tbody>
                    {r.lever_analysis.map((l) => (
                      <tr key={l.lever}>
                        <td>
                          {l.label} <span className="muted small">({l.options_available} options)</span>
                        </td>
                        <td className="num">{l.recovery_days ?? "-"}</td>
                        <td className="num">{fmtAed(l.cost_aed)}</td>
                        <td>
                          {l.why_rejected ?? "meets the target on its own"}
                          {l.cost_note && <div className="muted small">{l.cost_note}</div>}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
              {r.infeasibility && (
                <>
                  <h3>Why the target is blocked</h3>
                  <p className="muted small">{r.infeasibility.method}. {r.infeasibility.note}</p>
                  <table>
                    <thead>
                      <tr>
                        <th>Constraint group removed (diagnostic only)</th>
                        <th>Result</th>
                        <th className="num">Cost if removed</th>
                      </tr>
                    </thead>
                    <tbody>
                      {r.infeasibility.runs.map((x) => (
                        <tr key={x.relaxed}>
                          <td>{x.label}</td>
                          <td>{x.feasible_when_relaxed ? <Badge status="pending">target becomes reachable</Badge> : <span className="muted">still blocked ({x.status})</span>}</td>
                          <td className="num">{fmtAed(x.cost_aed)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                  <p>
                    <strong>Blocking groups:</strong> {r.infeasibility.blocking_groups.join(", ") || "no single group; the combination blocks the target"}
                  </p>
                </>
              )}
            </Card>
          )}
        </>
      )}

      <Card title="Saved scenarios">
        {scenarios.data?.length ? (
          <table>
            <thead>
              <tr>
                <th />
                <th>Scenario</th>
                <th>Finish</th>
                <th className="num">Recovery</th>
                <th className="num">Cost</th>
                <th>Status</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {scenarios.data.map((s) => (
                <tr key={s.scenario_id}>
                  <td>
                    <input
                      type="checkbox"
                      aria-label={`Compare ${s.label}`}
                      checked={compareIds.includes(s.scenario_id)}
                      onChange={(e) => setCompareIds(e.target.checked ? [...compareIds, s.scenario_id].slice(-4) : compareIds.filter((x) => x !== s.scenario_id))}
                    />
                  </td>
                  <td>
                    {s.label} <span className="muted small">v{s.version} · rev {s.revision}</span>
                    {s.stale && <Badge status="stale">stale inputs</Badge>}
                  </td>
                  <td>{fmtDate(s.finish)}</td>
                  <td className="num">{s.recovery_days}</td>
                  <td className="num">{fmtAed(s.cost_aed)}</td>
                  <td>
                    <Badge status={s.approved ? "approved" : "stale"}>{s.approval_label}</Badge>
                  </td>
                  <td>
                    {canSimulate && !s.stale && s.approved && (
                      <button className="link" onClick={() => void submit(s)}>
                        Submit for review
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <p className="muted">No saved scenarios yet. Save an alternative from a completed run.</p>
        )}
        {compareRows.length > 1 && (
          <div className="compare">
            <h3>Comparison</h3>
            <table>
              <thead>
                <tr>
                  <th />
                  {compareRows.map((s) => (
                    <th key={s.scenario_id}>{s.label}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {(
                  [
                    ["Finish", (s: Scenario) => fmtDate(s.finish)],
                    ["Recovery (calendar days)", (s: Scenario) => s.recovery_days],
                    ["Residual delay", (s: Scenario) => s.residual_delay_days],
                    ["Incremental cost", (s: Scenario) => fmtAed(s.cost_aed)],
                    ["Input revision", (s: Scenario) => s.revision],
                    ["Controlling constraint", (s: Scenario) => s.controlling],
                    ["Interventions", (s: Scenario) => s.interventions.map((i) => i.label).join("; ")],
                  ] as [string, (s: Scenario) => unknown][]
                ).map(([label, f]) => (
                  <tr key={label}>
                    <th>{label}</th>
                    {compareRows.map((s) => (
                      <td key={s.scenario_id} className="small">
                        {String(f(s) ?? "-")}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <Card title="Earlier runs">
        <table>
          <tbody>
            {(runs.data ?? []).slice(0, 10).map((x) => (
              <tr key={x.run_id} className={x.run_id === runId ? "selected" : ""}>
                <td>{new Date(x.created_at).toLocaleString("en-GB")}</td>
                <td>
                  target {String(x.request.target)} d · budget {x.request.budget ? fmtAed(Number(x.request.budget) / 100) : "approved"}
                  {Object.keys((x.request.delivery_shift_days as Record<string, number>) ?? {}).length > 0 && ` · ${JSON.stringify(x.request.delivery_shift_days)}`}
                </td>
                <td>rev {x.revision}</td>
                <td>
                  <Badge status={x.status} />
                </td>
                <td>
                  <button className="link" onClick={() => setRunId(x.run_id)}>
                    Open
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>
    </>
  );
}
