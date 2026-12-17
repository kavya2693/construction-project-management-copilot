export interface Gate {
  gate_id: string;
  name: string;
  kind: string;
  earliest_review_slot: string;
  responsible_role: string;
}

export interface Overview {
  project_id: string;
  name: string;
  synthetic: boolean;
  revision: number;
  fingerprint: string;
  status_date: string;
  timezone: string;
  contract_completion: string;
  baseline_completion: string | null;
  precedence_forecast_finish: string;
  precedence_variance_days: number;
  recovery_budget_aed: string;
  activity_count: number;
  outstanding_gates: Gate[];
  latest_analysis: null | {
    run_id: string;
    request: Record<string, unknown>;
    resource_forecast_finish: string | null;
    forecast_variance_days: number | null;
    target_outcome: TargetOutcome | null;
    recommended: Partial<Alternative>;
  };
  approved_review: null | { review_id: string; scenario_id: string };
}

export interface TargetOutcome {
  status: string;
  achievable_within_budget: boolean;
  statement: string;
}

export interface Intervention {
  kind: string;
  id: string;
  label: string;
  activity_id?: string;
}

export interface CostLine {
  source: string;
  kind: string;
  basis: string;
  fils: number;
}

export interface Alternative {
  label: string;
  status: string;
  feasible: boolean;
  validated?: boolean;
  approved: boolean;
  approval_label?: string;
  finish?: string;
  recovery_days?: number;
  residual_delay_days?: number;
  cost_aed?: string;
  remaining_budget_aed?: string;
  interventions?: Intervention[];
  cost_lines?: CostLine[];
  controlling?: { kind: string; summary: string; path?: string[] };
  note?: string;
  message?: string;
  scenario_ref?: string;
  validation?: { valid: boolean; violations?: unknown[]; conditional_gates?: string[]; blocked?: unknown[] };
  solver?: Record<string, unknown>;
  tie_break_note?: string;
}

export interface Lever {
  lever: string;
  label: string;
  status: string;
  options_available: number;
  recovery_days?: number;
  cost_aed?: string;
  cost_note?: string;
  why_rejected?: string;
  interventions?: Intervention[];
}

export interface SensitivityRun {
  relaxed: string;
  label: string;
  status: string;
  feasible_when_relaxed: boolean;
  cost_aed: string | null;
}

export interface SimulationResult {
  status: string;
  status_date?: string;
  contract_completion?: string;
  precedence_forecast_finish?: string;
  resource_forecast_finish?: string;
  forecast_variance_days?: number;
  precedence_variance_days?: number;
  target_recovery_days?: number;
  target_finish?: string;
  budget_aed?: string;
  overrides?: { delivery_shift_days: Record<string, number>; excluded_options: string[] };
  unchanged?: Alternative;
  target_outcome?: TargetOutcome;
  alternatives?: Alternative[];
  lever_analysis?: Lever[];
  infeasibility?: { method: string; runs: SensitivityRun[]; blocking_groups: string[]; precedence_bound_finish?: string; note?: string } | null;
  unknown_note?: string;
  error?: string;
}

export interface Run {
  run_id: string;
  status: string;
  revision: number;
  stale: boolean;
  request: Record<string, unknown>;
  assumptions: string[];
  wall_time_s: number;
  created_at: string;
  result: SimulationResult;
}

export interface Scenario {
  scenario_id: string;
  lineage_id: string;
  version: number;
  parent_id: string | null;
  label: string;
  revision: number;
  stale: boolean;
  scenario_hash: string;
  solver_run_id: string;
  created_by: string;
  created_at: string;
  finish: string | null;
  recovery_days: number | null;
  residual_delay_days: number | null;
  cost_aed: string | null;
  approved: boolean;
  approval_label: string | null;
  validated: boolean;
  status: string;
  interventions: Intervention[];
  controlling: string | null;
}

export interface ReviewHistory {
  action: string;
  accepted: boolean;
  reason: string;
  actor: string;
  role: string;
  channel: string;
  at: string;
  comment: string;
}

export interface Review {
  review_id: string;
  project_id: string;
  scenario_id: string;
  scenario_label: string | null;
  scenario_version: number | null;
  scenario_hash: string;
  input_revision: number;
  state: string;
  version: number;
  submitted_by: string;
  created_at: string;
  updated_at: string;
  note: string;
  history: ReviewHistory[];
}

export interface ScheduleActivity {
  id: string;
  wbs: string;
  name: string;
  kind: string;
  trade: string;
  zone: string;
  state: string;
  baseline_start: string | null;
  baseline_finish: string | null;
  start: string;
  finish: string;
  float_wd: number;
  critical: boolean;
  gate_status: string | null;
  scenario_start?: string;
  scenario_finish?: string;
  scenario_mode?: string | null;
}

export interface ScheduleView {
  project_id: string;
  revision: number;
  status_date: string;
  contract_completion: string;
  forecast_finish: string;
  activities: ScheduleActivity[];
  dependencies: { from: string; to: string; lag: number }[];
  critical_paths: string[][];
  near_critical: string[];
  milestones: { id: string; name: string; contract_date: string }[];
}

export interface AgentEventView {
  seq: number;
  agent: string;
  event_type: string;
  tool: string | null;
  trace_kind: string;
  evidence_ids: string[];
  input_tokens: number;
  output_tokens: number;
  cost_usd: number;
  elapsed_ms: number;
  detail: Record<string, unknown>;
}

export interface InvestigationView {
  investigation_id: string;
  status: string;
  mode: string;
  question: string;
  revision: number;
  limits: Record<string, unknown>;
  findings: {
    finding?: {
      summary: string;
      controlling_constraints: string[];
      recommended_scenario_ref: string | null;
      evidence_ids: string[];
      assumptions: string[];
      uncertainties: string[];
      required_decisions: string[];
      escalate: boolean;
      escalation_reason: string | null;
    } | null;
    checks?: Record<string, unknown>;
    fallback?: Record<string, unknown> | null;
    trace_kind?: string;
    error?: string;
  };
  usage: Record<string, unknown>;
  created_at: string;
  finished_at: string | null;
  events: AgentEventView[];
}
