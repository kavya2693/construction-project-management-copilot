import { useApp } from "../App";
import { Badge, Card, ErrorNote, EvidenceChips, Loading } from "../components/ui";
import { fmtDate } from "../format";
import { useLoad } from "../useLoad";

interface Driver {
  cause_id: string;
  kind: string;
  activity_ids: string[];
  description: string;
  evidence_ids: string[];
  magnitude_days: number;
  uncertainty: string;
  but_for_days: number;
  isolated_days: number;
  on_forecast_critical_path: boolean;
  forecast_float_days: number | null;
  upstream_chain: string[];
}

interface DelayView {
  method: string;
  baseline_rebuild_finish: string;
  as_progressed_rebuild_finish: string;
  forecast_finish: string;
  forecast_variance_days: number;
  rebuild_variance_days: number;
  unexplained_days: number;
  drivers: Driver[];
  non_driving_deviations: Driver[];
  critical_paths: string[][];
  evidence: Record<string, string>;
}

const KIND: Record<string, string> = {
  duration_overrun: "Duration overrun",
  approved_change: "Approved change",
  supplier_eta: "Supplier ETA revision",
  gate_slot: "Inspection slot",
};

export function DelaysPage() {
  const { projectId, revisionTick } = useApp();
  const { data, error, loading } = useLoad<DelayView>(`/api/projects/${projectId}/delays`, [revisionTick]);
  if (loading && !data) return <Loading />;
  if (error) return <ErrorNote error={error} />;
  if (!data) return null;
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Delay drivers</h1>
          <p className="muted">
            Forecast {fmtDate(data.forecast_finish)}, {data.forecast_variance_days} calendar days late. Individual impacts overlap and are not summed.
          </p>
        </div>
      </div>
      <Card title="Activities driving the forecast">
        <p className="muted small">{data.method}</p>
        <table>
          <thead>
            <tr>
              <th>Cause</th>
              <th>Type</th>
              <th className="num">But-for impact</th>
              <th className="num">Isolated impact</th>
              <th>On forecast critical path</th>
              <th>Evidence</th>
            </tr>
          </thead>
          <tbody>
            {data.drivers.map((d) => (
              <tr key={d.cause_id}>
                <td>
                  <strong>{d.description}</strong>
                  {d.uncertainty && <div className="muted small">{d.uncertainty}</div>}
                  {d.upstream_chain.length > 0 && <div className="muted small">via {d.upstream_chain.join(" → ")}</div>}
                </td>
                <td>{KIND[d.kind] ?? d.kind}</td>
                <td className="num">{d.but_for_days} d</td>
                <td className="num">{d.isolated_days} d</td>
                <td>{d.on_forecast_critical_path ? <Badge status="critical">yes</Badge> : <span className="muted">no{d.forecast_float_days !== null ? ` (float ${d.forecast_float_days} wd)` : ""}</span>}</td>
                <td>
                  <EvidenceChips ids={d.evidence_ids} index={data.evidence} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        <p className="muted small">
          But-for impact: finish change if only this deviation had not happened. Isolated impact: finish change from this deviation alone on the baseline. Rebuilt finish {fmtDate(data.as_progressed_rebuild_finish)} vs baseline rebuild{" "}
          {fmtDate(data.baseline_rebuild_finish)}; unexplained by recorded deviations: {data.unexplained_days} d.
        </p>
      </Card>
      <Card title="Recorded deviations that do not drive the finish">
        <p className="muted small">These are real deviations with float remaining. They look serious but do not move the forecast completion on their own.</p>
        <table>
          <thead>
            <tr>
              <th>Deviation</th>
              <th>Type</th>
              <th className="num">Size</th>
              <th className="num">Float on forecast</th>
              <th>Evidence</th>
            </tr>
          </thead>
          <tbody>
            {data.non_driving_deviations.map((d) => (
              <tr key={d.cause_id}>
                <td>
                  {d.description}
                  {d.uncertainty && <div className="muted small">{d.uncertainty}</div>}
                </td>
                <td>{KIND[d.kind] ?? d.kind}</td>
                <td className="num">{d.magnitude_days} d</td>
                <td className="num">{d.forecast_float_days ?? "-"} {d.forecast_float_days !== null ? "wd" : ""}</td>
                <td>
                  <EvidenceChips ids={d.evidence_ids} index={data.evidence} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>
      <Card title="Critical paths on the forecast">
        {data.critical_paths.map((p, i) => (
          <p key={i} className="path">
            <strong>Path {i + 1}:</strong> {p.join(" → ")}
          </p>
        ))}
      </Card>
    </>
  );
}
