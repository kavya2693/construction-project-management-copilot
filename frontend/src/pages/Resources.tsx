import { useMemo } from "react";
import { useApp } from "../App";
import { Heatmap } from "../components/Charts";
import { Badge, Card, ErrorNote, Loading } from "../components/ui";
import { daysBetween, fmtAed, fmtDate } from "../format";
import { useLoad } from "../useLoad";

interface ResourcesView {
  resources: { resource_id: string; name: string; kind: string; capacity: number; subcontractor: string; window: [string | null, string | null]; weekly_utilisation: Record<string, number> }[];
  procurement: {
    order_id: string;
    item: string;
    supplier: string;
    baseline_eta: string;
    revised_eta: string;
    confidence: string;
    evidence_id: string;
    deliveries: { option_id: string; date: string; quantity: number }[];
    linked: { activity_id: string; float_wd: number; start: string }[];
  }[];
  gates: {
    gate_id: string;
    activity_id: string;
    name: string;
    kind: string;
    status: string;
    responsible_role: string;
    evidence_id: string;
    earliest_review_slot: string | null;
    planned: string;
    downstream: string[];
  }[];
  options: { modes: number; resource_options: { option_id: string; resource_id: string; description: string; cost_aed: string }[] };
}

export function ResourcesPage() {
  const { projectId, revisionTick } = useApp();
  const { data, error, loading } = useLoad<ResourcesView>(`/api/projects/${projectId}/resources`, [revisionTick]);
  const weeks = useMemo(() => {
    const all = new Set<string>();
    data?.resources.forEach((r) => Object.keys(r.weekly_utilisation).forEach((w) => all.add(w)));
    return Array.from(all).sort();
  }, [data]);
  if (loading && !data) return <Loading />;
  if (error) return <ErrorNote error={error} />;
  if (!data) return null;
  const rows = data.resources
    .filter((r) => Object.keys(r.weekly_utilisation).length > 0)
    .map((r) => ({ id: r.resource_id, label: `${r.name} (${r.capacity})`, values: r.weekly_utilisation }));
  const windowed = data.resources.filter((r) => r.window[0] || r.window[1] || r.subcontractor);
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Resource allocation, procurement and gates</h1>
          <p className="muted">Remaining work on the precedence forecast. Capacity breaches here are resolved by the resource-constrained analysis.</p>
        </div>
      </div>
      <Card title="Weekly utilisation">
        <div className="legend">
          <span className="lg hm-u1" /> &lt;50% <span className="lg hm-u2" /> 50–80% <span className="lg hm-u3" /> 80–100% <span className="lg hm-u4" /> above capacity
        </div>
        <Heatmap rows={rows} weeks={weeks} />
      </Card>
      <div className="grid2">
        <Card title="Procurement timeline">
          <table>
            <thead>
              <tr>
                <th>Order</th>
                <th>Baseline ETA</th>
                <th>Supplier ETA</th>
                <th className="num">Slip</th>
                <th>Linked work (float)</th>
              </tr>
            </thead>
            <tbody>
              {data.procurement.map((o) => {
                const slip = daysBetween(o.baseline_eta, o.revised_eta);
                return (
                  <tr key={o.order_id}>
                    <td>
                      <strong>{o.item}</strong>
                      <div className="muted small">
                        {o.order_id} · {o.supplier} · {o.confidence.replace("_", " ")}
                      </div>
                    </td>
                    <td>{fmtDate(o.baseline_eta)}</td>
                    <td>{fmtDate(o.revised_eta)}</td>
                    <td className="num">{slip > 0 ? <Badge status={slip > 14 ? "stale" : "pending"}>+{slip} d</Badge> : "0"}</td>
                    <td>
                      {o.linked.map((l) => (
                        <div key={l.activity_id}>
                          {l.activity_id} from {fmtDate(l.start)} <span className={l.float_wd <= 0 ? "bad-text" : "muted"}>({l.float_wd} wd)</span>
                        </div>
                      ))}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </Card>
        <Card title="Subcontractor and equipment windows">
          <table>
            <thead>
              <tr>
                <th>Resource</th>
                <th>Available</th>
                <th className="num">Capacity</th>
              </tr>
            </thead>
            <tbody>
              {windowed.map((r) => (
                <tr key={r.resource_id}>
                  <td>
                    <strong>{r.name}</strong>
                    <div className="muted small">{r.subcontractor || r.kind}</div>
                  </td>
                  <td>{r.window[0] || r.window[1] ? `${fmtDate(r.window[0])} – ${fmtDate(r.window[1])}` : "open"}</td>
                  <td className="num">{r.capacity}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <h3>Approved capacity additions</h3>
          <ul className="plain">
            {data.options.resource_options.map((o) => (
              <li key={o.option_id}>
                {o.description} <span className="muted">({o.resource_id}, {fmtAed(o.cost_aed)})</span>
              </li>
            ))}
          </ul>
        </Card>
      </div>
      <Card title="Inspection and safety gate register">
        <table>
          <thead>
            <tr>
              <th>Gate</th>
              <th>Status</th>
              <th>Planned</th>
              <th>Earliest review slot</th>
              <th>Responsible role</th>
              <th>Blocks</th>
            </tr>
          </thead>
          <tbody>
            {data.gates.map((g) => (
              <tr key={g.gate_id}>
                <td>
                  <strong>{g.gate_id}</strong> {g.name}
                  <div className="muted small">
                    {g.kind} · {g.evidence_id}
                  </div>
                </td>
                <td>
                  <Badge status={g.status === "passed" ? "passed" : "pending"}>{g.status}</Badge>
                </td>
                <td>{fmtDate(g.planned)}</td>
                <td>{fmtDate(g.earliest_review_slot)}</td>
                <td>{g.responsible_role}</td>
                <td className="small">{g.downstream.join(", ") || "-"}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <p className="muted small">Pending gates are unresolved prerequisites. Downstream work cannot start until a qualified reviewer records the gate as passed; this tool never records that.</p>
      </Card>
    </>
  );
}
