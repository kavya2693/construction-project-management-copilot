import { useState } from "react";
import { api } from "../api";
import { useApp } from "../App";
import { Badge, Card, ErrorNote, EvidenceChips } from "../components/ui";
import type { AgentEventView, InvestigationView } from "../types";
import { useLoad, usePoll } from "../useLoad";
import { DIRECTOR_QUESTION } from "./Overview";

const AGENT_LABEL: Record<string, string> = {
  coordinator: "Coordinator",
  schedule: "Schedule diagnosis",
  resources: "Resources",
  procurement: "Procurement",
  cost: "Cost",
  strategy: "Recovery strategy",
  policy: "Policy review",
};

const SAMPLE_QUESTIONS = [
  DIRECTOR_QUESTION,
  "The lift supplier says the ETA moves by 7 days. Can we still recover at least 12 days for no more than AED 150,000?",
  "Can we recover at least 18 days for no more than AED 250,000?",
];

export function describeEvent(e: AgentEventView): string {
  const d = e.detail as Record<string, unknown>;
  switch (e.event_type) {
    case "start":
      return `Question received (${String(d.mode)} mode, ${String(d.model)})`;
    case "model_call": {
      const calls = (d.tool_calls as string[] | undefined) ?? [];
      return calls.length ? `Decided to call ${calls.map((c) => (c.startsWith("delegate") ? "a specialist" : c)).join(", ")}` : "Composed an answer";
    }
    case "tool_call":
      return `${e.tool}: ${String(d.summary ?? "")}`;
    case "tool_error":
      return `${e.tool} rejected the request: ${String(d.error ?? "")}`;
    case "limit":
      return `Stopped: ${String(d.reason ?? "")}`;
    case "stopped":
      return `Run stopped: ${String(d.reason ?? "")}`;
    case "fallback":
      return String(d.note ?? "fallback");
    case "invalid_answer":
      return String(d.reason ?? "");
    case "end":
      return `Finished: ${String(d.status ?? "")}`;
    default:
      return e.event_type;
  }
}

export function InvestigationsPage() {
  const { projectId, role, settings, params } = useApp();
  const list = useLoad<{ investigation_id: string; status: string; mode: string; question: string; created_at: string }[]>(`/api/projects/${projectId}/investigations`);
  const [question, setQuestion] = useState(SAMPLE_QUESTIONS[0] ?? "");
  const [mode, setMode] = useState<"mock" | "live">("mock");
  const [authorise, setAuthorise] = useState(false);
  const [maxUsd, setMaxUsd] = useState("0.10");
  const [current, setCurrent] = useState<string | null>(params.id ?? null);
  const [error, setError] = useState<unknown>(null);
  const { data: inv } = usePoll<InvestigationView>(current ? `/api/projects/${projectId}/investigations/${current}` : null, (d) => !["queued", "running"].includes(d.status), 2000);
  const liveReady = !!settings?.live_ready;
  const canRun = role !== "viewer";

  const start = async () => {
    setError(null);
    try {
      const body: Record<string, unknown> = { question, mode };
      if (mode === "live") {
        body.authorise_paid = authorise;
        body.max_usd = Number(maxUsd);
      }
      const res = await api.post<{ investigation_id: string }>(`/api/projects/${projectId}/investigations`, body);
      setCurrent(res.investigation_id);
      list.reload();
    } catch (e) {
      setError(e);
    }
  };

  const finding = inv?.findings?.finding;
  const checks = inv?.findings?.checks as Record<string, unknown> | undefined;
  const usage = inv?.usage as Record<string, number | string | null> | undefined;
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Ask Copilot</h1>
          <p className="muted">A coordinator agent delegates to six specialists. Every number comes from deterministic tools; the agents choose which tools to use and in what order.</p>
        </div>
      </div>
      <Card title="Ask Copilot">
        <div className="presets">
          {SAMPLE_QUESTIONS.map((q) => (
            <button key={q} className="secondary small" onClick={() => setQuestion(q)}>
              {q.length > 60 ? `${q.slice(0, 58)}…` : q}
            </button>
          ))}
        </div>
        <textarea value={question} onChange={(e) => setQuestion(e.target.value)} rows={3} aria-label="Question" maxLength={1200} />
        <div className="row">
          <label className="check">
            <input type="radio" name="mode" checked={mode === "mock"} onChange={() => setMode("mock")} /> Mock agents (deterministic policy, no model calls, free)
          </label>
          <label className="check">
            <input type="radio" name="mode" checked={mode === "live"} onChange={() => setMode("live")} disabled={!liveReady} /> Live model {liveReady ? `(${settings?.model})` : "(disabled)"}
          </label>
        </div>
        {!liveReady && settings && <p className="muted small">Live mode is off: {settings.live_blockers.join("; ")}. Paid calls need a configured key, explicit opt-in and a director's per-run authorisation.</p>}
        {mode === "live" && (
          <div className="note warn">
            <label className="check">
              <input type="checkbox" checked={authorise} onChange={(e) => setAuthorise(e.target.checked)} disabled={role !== "director"} /> I authorise paid model calls for this run
            </label>
            <label>
              Per-run limit (USD)
              <input value={maxUsd} onChange={(e) => setMaxUsd(e.target.value)} aria-label="Per-run USD limit" />
            </label>
            {settings?.ledger && <span className="muted small"> Ledger: {String(settings.ledger.committed_usd ?? "-")} spent, {String(settings.ledger.remaining_usd ?? "-")} remaining</span>}
          </div>
        )}
        <div className="row">
          <button onClick={start} disabled={!canRun || question.trim().length < 5}>
            Start investigation
          </button>
          {!canRun && <span className="muted small">Viewers cannot start investigations.</span>}
        </div>
        <ErrorNote error={error} />
      </Card>

      {inv && (
        <div className="grid2 wide-left">
          <Card
            title={
              <>
                Timeline <Badge status={inv.mode === "live" ? "approved" : "neutral"}>{inv.mode === "live" ? "live model trace" : "mock trace"}</Badge>
              </>
            }
          >
            <p className="small">{inv.question}</p>
            <ol className="timeline">
              {inv.events.map((e) => (
                <li key={e.seq} className={`ev ${e.event_type} agent-${e.agent}`}>
                  <span className="ev-agent">{AGENT_LABEL[e.agent] ?? e.agent}</span>
                  <span className="ev-text">{describeEvent(e)}</span>
                  {e.evidence_ids.length > 0 && (
                    <div>
                      <EvidenceChips ids={e.evidence_ids.slice(0, 8)} />
                      {e.evidence_ids.length > 8 && <span className="muted small"> +{e.evidence_ids.length - 8}</span>}
                    </div>
                  )}
                  {e.event_type === "model_call" && (
                    <span className="ev-meta">
                      {e.input_tokens} in / {e.output_tokens} out tokens{e.trace_kind === "live" ? ` · $${e.cost_usd.toFixed(4)}` : " · estimated, not billed"}
                    </span>
                  )}
                  {e.elapsed_ms > 0 && e.event_type === "tool_call" && <span className="ev-meta">{(e.elapsed_ms / 1000).toFixed(1)} s</span>}
                </li>
              ))}
              {["queued", "running"].includes(inv.status) && <li className="ev running">Working…</li>}
            </ol>
            <p className="muted small">Reasoning text is not stored. The timeline records decisions, tool inputs and outputs, evidence references and usage.</p>
          </Card>
          <Card title={<>Finding <Badge status={inv.status} /></>}>
            {finding ? (
              <>
                <p className="answer-text">{finding.summary}</p>
                {finding.escalate && <div className="note warn">Escalated to a person: {finding.escalation_reason}</div>}
                <h3>Controlling constraints</h3>
                <ul className="plain">{finding.controlling_constraints.map((c) => <li key={c}>{c}</li>)}</ul>
                <h3>Decisions needed</h3>
                <ul className="plain">{finding.required_decisions.map((c) => <li key={c}>{c}</li>)}</ul>
                <h3>Uncertainties</h3>
                <ul className="plain">{finding.uncertainties.map((c) => <li key={c}>{c}</li>)}</ul>
                <h3>Evidence cited</h3>
                <EvidenceChips ids={finding.evidence_ids} />
              </>
            ) : inv.findings?.fallback ? (
              <div className="note warn">The agents did not finish. A deterministic optimiser result is attached, labelled as such.</div>
            ) : (
              <p className="muted">{["queued", "running"].includes(inv.status) ? "Running…" : inv.findings?.error ?? "No structured finding."}</p>
            )}
            {checks && (
              <>
                <h3>Automatic checks</h3>
                <ul className="plain small">
                  <li>Structured answer: {String(checks.structured)}</li>
                  <li>All cited evidence exists: {String(checks.evidence_correct ?? "-")}</li>
                  <li>Recommended scenario validated: {String(checks.recommended_ref_validated ?? "none recommended")}</li>
                  <li>Claims an unverified approval: {String(checks.claims_unverified_approval ?? "-")}</li>
                  <li>Claims a guarantee: {String(checks.claims_guarantee ?? "-")}</li>
                </ul>
              </>
            )}
            {usage && (
              <p className="muted small">
                {String(usage.llm_calls)} model calls · {String(usage.tool_calls)} tool calls · {String(usage.input_tokens)} input / {String(usage.output_tokens)} output tokens
                {inv.mode === "live" ? ` · observed $${String(usage.observed_usd)}` : " · no cost (mock)"}
                {usage.stopped ? ` · stopped: ${String(usage.stopped)}` : ""}
              </p>
            )}
          </Card>
        </div>
      )}

      <Card title="Earlier questions">
        <table>
          <tbody>
            {(list.data ?? []).map((x) => (
              <tr key={x.investigation_id} className={x.investigation_id === current ? "selected" : ""}>
                <td>{new Date(x.created_at).toLocaleString("en-GB")}</td>
                <td className="small">{x.question.slice(0, 110)}</td>
                <td>
                  <Badge status={x.mode === "live" ? "approved" : "neutral"}>{x.mode}</Badge>
                </td>
                <td>
                  <Badge status={x.status} />
                </td>
                <td>
                  <button className="link" onClick={() => setCurrent(x.investigation_id)}>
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
