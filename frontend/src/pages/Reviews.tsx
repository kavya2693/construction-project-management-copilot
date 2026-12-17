import { useRef, useState } from "react";
import { api, newIdempotencyKey } from "../api";
import { useApp } from "../App";
import { Badge, Card, ErrorNote } from "../components/ui";
import { fmtDate } from "../format";
import type { Review, Scenario } from "../types";
import { useLoad } from "../useLoad";

interface Revisions {
  current_revision: number;
  revisions: { revision: number; parent_revision: number | null; fingerprint: string; source_name: string; note: string; created_by: string; created_at: string }[];
  import_attempts: { accepted: boolean; source_name: string; revision: number | null; issues: { table: string; row: number | null; column: string | null; message: string }[]; created_at: string }[];
}

const ACTIONS: Record<string, string[]> = { submitted: ["approve", "reject", "pause"], paused: ["resume", "reject"] };

export function ReviewsPage() {
  const { projectId, role, bump, revisionTick } = useApp();
  const reviews = useLoad<Review[]>(`/api/projects/${projectId}/reviews`, [revisionTick]);
  const scenarios = useLoad<Scenario[]>(`/api/projects/${projectId}/scenarios`, [revisionTick]);
  const revisions = useLoad<Revisions>(`/api/projects/${projectId}/revisions`, [revisionTick]);
  const [error, setError] = useState<unknown>(null);
  const [note, setNote] = useState<string | null>(null);
  const [comment, setComment] = useState("");
  const [importResult, setImportResult] = useState<Record<string, unknown> | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  const decide = async (r: Review, action: string) => {
    setError(null);
    setNote(null);
    try {
      await api.post(
        `/api/reviews/${r.review_id}/decision`,
        { action, expected_version: r.version, scenario_hash: r.scenario_hash, input_revision: r.input_revision, comment },
        { "Idempotency-Key": newIdempotencyKey() },
      );
      setNote(`Recorded: ${action}.`);
      setComment("");
    } catch (e) {
      setError(e);
    } finally {
      reviews.reload();
      bump();
    }
  };

  const upload = async () => {
    const files = fileRef.current?.files;
    if (!files?.length) return;
    const fd = new FormData();
    Array.from(files).forEach((f) => fd.append("files", f));
    setError(null);
    try {
      const res = await api.post<Record<string, unknown>>(`/api/imports?project_id=${encodeURIComponent(projectId)}`, fd);
      setImportResult(res);
      bump();
    } catch (e) {
      setError(e);
    }
  };

  const restore = async (rev: number) => {
    setError(null);
    try {
      const res = await api.post<{ revision: number }>(`/api/projects/${projectId}/revisions/${rev}/restore`);
      setNote(`Revision ${rev} re-issued as revision ${res.revision}. Earlier history is unchanged.`);
      bump();
    } catch (e) {
      setError(e);
    }
  };

  const exportFile = async (kind: "pdf" | "xlsx") => {
    const ids = (scenarios.data ?? []).filter((s) => !s.stale).slice(0, 4).map((s) => `scenario_ids=${s.scenario_id}`).join("&");
    const path = kind === "pdf" ? `/api/projects/${projectId}/exports/summary.pdf?${ids}` : `/api/projects/${projectId}/exports/scenarios.xlsx?${ids}`;
    try {
      await api.download(path, `${projectId}-${kind === "pdf" ? "recovery-summary.pdf" : "scenarios.xlsx"}`);
    } catch (e) {
      setError(e);
    }
  };

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Approvals, revisions and history</h1>
          <p className="muted">Decisions are bound to the reviewer's role, the project, the scenario fingerprint, the input revision and a time. Any change to the inputs makes open and approved reviews stale.</p>
        </div>
        <div className="row">
          <button className="secondary" onClick={() => void exportFile("pdf")}>
            Executive summary (PDF)
          </button>
          <button className="secondary" onClick={() => void exportFile("xlsx")}>
            Scenario workbook (XLSX)
          </button>
        </div>
      </div>
      {note && <div className="note">{note}</div>}
      <ErrorNote error={error} />
      <Card title="Review queue">
        {role !== "director" && <p className="muted small">Signed in as {role}: you can see the queue but only a project director can record decisions.</p>}
        <input placeholder="Comment for the decision record (optional)" value={comment} onChange={(e) => setComment(e.target.value)} aria-label="Decision comment" className="wide" />
        {reviews.data?.length ? (
          reviews.data.map((r) => (
            <div key={r.review_id} className="review">
              <div className="review-head">
                <div>
                  <strong>{r.scenario_label}</strong> <span className="muted small">v{r.scenario_version} · input revision {r.input_revision} · review version {r.version}</span>
                  <div className="muted small">
                    scenario {r.scenario_hash.slice(0, 12)} · submitted by {r.submitted_by} · {new Date(r.created_at).toLocaleString("en-GB")}
                  </div>
                </div>
                <Badge status={r.state} />
                <div className="row">
                  {(ACTIONS[r.state] ?? []).map((a) => (
                    <button key={a} className={a === "approve" ? "" : "secondary"} onClick={() => void decide(r, a)} aria-label={`${a} review ${r.review_id}`}>
                      {a}
                    </button>
                  ))}
                  {r.state === "stale" && (
                    <button className="secondary" onClick={() => void decide(r, "approve")} title="Demonstrates that a stale approval is refused">
                      try approve (stale)
                    </button>
                  )}
                </div>
              </div>
              <ol className="history">
                {r.history.map((h, i) => (
                  <li key={i} className={h.accepted ? "" : "refused"}>
                    <span className="small">{new Date(h.at).toLocaleString("en-GB")}</span> <strong>{h.action}</strong> by {h.actor} ({h.role}, {h.channel}){" "}
                    {!h.accepted && <Badge status="rejected">refused</Badge>} {h.reason && <span className="small">{h.reason}</span>} {h.comment && <em className="small">“{h.comment}”</em>}
                  </li>
                ))}
              </ol>
            </div>
          ))
        ) : (
          <p className="muted">No reviews yet. Submit a saved scenario from the simulator.</p>
        )}
        <p className="muted small">{reviews.data?.[0]?.note}</p>
      </Card>
      <div className="grid2">
        <Card title="Input revisions">
          <table>
            <thead>
              <tr>
                <th>Revision</th>
                <th>Source</th>
                <th>Created</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {revisions.data?.revisions.map((r) => (
                <tr key={r.revision}>
                  <td>
                    {r.revision} {r.revision === revisions.data?.current_revision && <Badge status="approved">current</Badge>}
                    <div className="muted small">{r.fingerprint.slice(0, 12)}</div>
                  </td>
                  <td className="small">
                    {r.source_name}
                    {r.note && <div className="muted">{r.note}</div>}
                  </td>
                  <td className="small">{new Date(r.created_at).toLocaleString("en-GB")}</td>
                  <td>
                    {r.revision !== revisions.data?.current_revision && role !== "viewer" && (
                      <button className="link" onClick={() => void restore(r.revision)}>
                        Roll back to this
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </Card>
        <Card title="Import a batch">
          <p className="small">
            Upload one .xlsx workbook or one or more CSV files named after their tables. A partial batch replaces only the tables it contains. Templates:{" "}
            <a href="/api/templates/import_template.xlsx">Excel</a> · <a href="/api/templates/import_template_csv.zip">CSV</a>.
          </p>
          <input ref={fileRef} type="file" multiple accept=".csv,.xlsx" aria-label="Import files" disabled={role === "viewer"} />
          <button onClick={() => void upload()} disabled={role === "viewer"}>
            Validate and import
          </button>
          {importResult && (
            <div className={`note ${importResult.accepted ? "" : "bad"}`}>
              {importResult.accepted ? (
                <>
                  Accepted as revision {String(importResult.revision)}
                  {importResult.unchanged ? " (no change from current)" : ""}. {importResult.invalidated_reviews ? `${String(importResult.invalidated_reviews)} review(s) marked stale.` : ""}
                </>
              ) : (
                <>
                  Rejected. Nothing was changed.
                  <ul className="plain small">
                    {(importResult.issues as { table: string; row: number | null; column: string | null; message: string }[]).slice(0, 12).map((i, k) => (
                      <li key={k}>
                        {i.table}
                        {i.row !== null ? ` row ${i.row}` : ""}
                        {i.column ? ` · ${i.column}` : ""}: {i.message}
                      </li>
                    ))}
                  </ul>
                </>
              )}
            </div>
          )}
          <h3>Recent import attempts</h3>
          <ul className="plain small">
            {revisions.data?.import_attempts.slice(0, 6).map((a, i) => (
              <li key={i}>
                <Badge status={a.accepted ? "approved" : "rejected"}>{a.accepted ? "accepted" : "rejected"}</Badge> {a.source_name.slice(0, 60)} · {fmtDate(a.created_at.slice(0, 10))}
                {!a.accepted && a.issues[0] && <span className="muted"> · {a.issues[0].message}</span>}
              </li>
            ))}
          </ul>
        </Card>
      </div>
    </>
  );
}
