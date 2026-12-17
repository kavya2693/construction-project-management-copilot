import { Badge, Card, ErrorNote, Loading } from "../components/ui";
import { useLoad } from "../useLoad";

interface Metric {
  name: string;
  numerator: number;
  denominator: number;
  value: number | null;
}

interface CaseResult {
  case_id: string;
  group: string;
  project_id: string;
  held_out: boolean;
  seed: number | null;
  system: string;
  passed: boolean;
  checks: Record<string, boolean>;
  notes?: string;
}

export interface EvalReport {
  kind: "offline" | "mock" | "live";
  generated_at: string;
  description: string;
  systems: string[];
  metrics: Record<string, Metric[]>;
  by_group: Record<string, Record<string, { passed: number; total: number }>>;
  cases: CaseResult[];
  usage?: Record<string, unknown>;
  limitations?: string[];
}

function pct(m: Metric): string {
  return m.value === null ? "n/a" : `${(m.value * 100).toFixed(0)}%`;
}

function Report({ report }: { report: EvalReport }) {
  const groups = Object.keys(report.by_group[report.systems[0] ?? ""] ?? {});
  return (
    <>
      <p className="small">
        {report.description} Generated {new Date(report.generated_at).toLocaleString("en-GB")}.
      </p>
      <table>
        <thead>
          <tr>
            <th>Metric</th>
            {report.systems.map((s) => (
              <th key={s} className="num">
                {s}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {(report.metrics[report.systems[0] ?? ""] ?? []).map((m) => (
            <tr key={m.name}>
              <td>{m.name}</td>
              {report.systems.map((s) => {
                const x = report.metrics[s]?.find((y) => y.name === m.name);
                return (
                  <td key={s} className="num">
                    {x ? `${pct(x)} (${x.numerator}/${x.denominator})` : "-"}
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
      <h3>Pass rate by group</h3>
      <table>
        <thead>
          <tr>
            <th>Group</th>
            {report.systems.map((s) => (
              <th key={s} className="num">
                {s}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {groups.map((g) => (
            <tr key={g}>
              <td>{g}</td>
              {report.systems.map((s) => {
                const x = report.by_group[s]?.[g];
                return (
                  <td key={s} className="num">
                    {x ? `${x.passed}/${x.total}` : "-"}
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
      <details>
        <summary>Case results ({report.cases.length})</summary>
        <table>
          <thead>
            <tr>
              <th>Case</th>
              <th>Group</th>
              <th>Project</th>
              <th>System</th>
              <th>Result</th>
              <th>Failed checks</th>
            </tr>
          </thead>
          <tbody>
            {report.cases.map((c, i) => (
              <tr key={`${c.case_id}-${c.system}-${c.seed}-${i}`}>
                <td>
                  {c.case_id}
                  {c.seed !== null ? ` · seed ${c.seed}` : ""}
                </td>
                <td>{c.group}</td>
                <td>
                  {c.project_id}
                  {c.held_out && <Badge status="pending">held out</Badge>}
                </td>
                <td>{c.system}</td>
                <td>
                  <Badge status={c.passed ? "passed" : "failed"}>{c.passed ? "pass" : "fail"}</Badge>
                </td>
                <td className="small">
                  {Object.entries(c.checks)
                    .filter(([, v]) => !v)
                    .map(([k]) => k)
                    .join(", ") || "-"}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </details>
      {report.usage && <p className="muted small">Usage: {JSON.stringify(report.usage)}</p>}
      {report.limitations && (
        <ul className="plain small">
          {report.limitations.map((l) => (
            <li key={l}>{l}</li>
          ))}
        </ul>
      )}
    </>
  );
}

export function EvaluationPage() {
  const { data, error, loading } = useLoad<{ offline: EvalReport | null; mock: EvalReport | null; live: EvalReport | null }>("/api/evaluation");
  if (loading && !data) return <Loading />;
  if (error) return <ErrorNote error={error} />;
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Evaluation</h1>
          <p className="muted">Scored against answer keys kept outside the application. Offline, mock-agent and live-model results are reported separately and never mixed.</p>
        </div>
      </div>
      <Card title="Offline: deterministic engine and baselines">{data?.offline ? <Report report={data.offline} /> : <p className="muted">No offline evaluation results yet.</p>}</Card>
      <Card title="Mock agents: orchestration with a deterministic policy (no model calls)">{data?.mock ? <Report report={data.mock} /> : <p className="muted">No mock-agent results yet.</p>}</Card>
      <Card title="Live model">{data?.live ? <Report report={data.live} /> : <p className="muted">No live evaluation has been run. Live runs require explicit authorisation and are budget-capped.</p>}</Card>
    </>
  );
}
