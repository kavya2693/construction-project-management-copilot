import { useApp } from "../App";
import { Badge, Card, ErrorNote, Kpi, Loading } from "../components/ui";
import { fmtAed, fmtDate, plural } from "../format";
import type { Overview } from "../types";
import { useLoad } from "../useLoad";

export const DIRECTOR_QUESTION =
  "Our forecast completion is 18 days late. Can we recover at least 12 days for no more than AED 250,000 while meeting every mandatory inspection, safety and resource constraint?";

export function OverviewPage() {
  const { projectId, go, revisionTick } = useApp();
  const { data, error, loading } = useLoad<Overview>(`/api/projects/${projectId}/overview`, [revisionTick]);
  if (loading && !data) return <Loading />;
  if (error) return <ErrorNote error={error} />;
  if (!data) return null;
  const la = data.latest_analysis;
  const variance = data.precedence_variance_days;
  return (
    <>
      <div className="page-head">
        <div>
          <h1>{data.name}</h1>
          <p className="muted">
            Status date {fmtDate(data.status_date)} · {data.activity_count} activities · input revision {data.revision}
            {data.synthetic && " · synthetic data"}
          </p>
        </div>
      </div>
      <div className="kpis">
        <Kpi label="Contract completion" value={fmtDate(data.contract_completion)} />
        <Kpi
          label="Forecast completion"
          value={fmtDate(la?.resource_forecast_finish ?? data.precedence_forecast_finish)}
          sub={`${plural(la?.forecast_variance_days ?? variance, "calendar day")} late`}
          tone={variance > 0 ? "bad" : "good"}
        />
        <Kpi label="Approved recovery budget" value={fmtAed(data.recovery_budget_aed)} />
        <Kpi label="Outstanding inspections and gates" value={data.outstanding_gates.length} sub="not approved by this tool" tone={data.outstanding_gates.length ? "warn" : undefined} />
      </div>

      <Card title="The director's question">
        <blockquote className="question">{DIRECTOR_QUESTION}</blockquote>
        {la?.target_outcome ? (
          <div className="answer">
            <Badge status={la.target_outcome.achievable_within_budget ? "feasible" : la.target_outcome.status}>
              {la.target_outcome.achievable_within_budget ? "Achievable within budget" : la.target_outcome.status === "unknown" ? "Not resolved in time limit" : "Not achievable within budget"}
            </Badge>
            <p className="answer-text">{la.target_outcome.statement}</p>
            {la.recommended?.label && (
              <dl className="facts">
                <dt>Recommended alternative</dt>
                <dd>{la.recommended.label}</dd>
                <dt>Scenario finish</dt>
                <dd>{fmtDate(la.recommended.finish)}</dd>
                <dt>Recovery</dt>
                <dd>{la.recommended.recovery_days ?? "-"} calendar days</dd>
                <dt>Residual delay</dt>
                <dd>{la.recommended.residual_delay_days ?? "-"} calendar days</dd>
                <dt>Incremental cost</dt>
                <dd>{fmtAed(la.recommended.cost_aed)}</dd>
                <dt>Budget remaining</dt>
                <dd>{fmtAed(la.recommended.remaining_budget_aed)}</dd>
              </dl>
            )}
            <div className="row">
              <button onClick={() => go("simulator", { run: la.run_id })}>Open analysis</button>
              <button className="secondary" onClick={() => go("schedule", { run: la.run_id })}>
                Compare on Gantt
              </button>
            </div>
          </div>
        ) : (
          <div className="answer">
            <p>No recovery analysis has been run on this input revision yet.</p>
            <button onClick={() => go("simulator")}>Run the analysis</button>
          </div>
        )}
        <p className="muted small">Results are planning analysis on the recorded data, not a guarantee. Pending inspections stay unresolved until a qualified reviewer records them.</p>
      </Card>

      <div className="grid2">
        <Card title="Outstanding inspections and gates">
          <table>
            <thead>
              <tr>
                <th>Gate</th>
                <th>Earliest review slot</th>
                <th>Responsible role</th>
              </tr>
            </thead>
            <tbody>
              {data.outstanding_gates.map((g) => (
                <tr key={g.gate_id}>
                  <td>
                    <strong>{g.gate_id}</strong> {g.name}
                  </td>
                  <td>{fmtDate(g.earliest_review_slot)}</td>
                  <td>{g.responsible_role}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Card>
        <Card title="Review status">
          {data.approved_review ? (
            <p>
              <Badge status="approved" /> A scenario on this input revision has a recorded approval decision.{" "}
              <a href="#/reviews">Open review history</a>
            </p>
          ) : (
            <p className="muted">No scenario on the current input revision has an approval decision. Approvals made on earlier revisions are marked stale.</p>
          )}
          <p className="muted small">A recorded approval is a planning decision only. It does not approve inspections, release downstream work or instruct site work.</p>
        </Card>
      </div>
    </>
  );
}
