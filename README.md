# Construction Project Management Copilot

[![CI](https://github.com/kavya2693/construction-project-management-copilot/actions/workflows/ci.yml/badge.svg)](https://github.com/kavya2693/construction-project-management-copilot/actions/workflows/ci.yml)

Decision support for recovering a late construction schedule. For a project that is forecast late, it answers:

- which activities drive the delay;
- how many days can be recovered within a budget, and at what incremental cost;
- which decisions still need a person.

Stack: Python 3.12, FastAPI, OR-Tools CP-SAT, CrewAI, PostgreSQL 16, React + TypeScript. MIT licence. All data is synthetic.

![Demo: delay drivers, a 12-day target on an AED 100,000 budget, and a mock Ask Copilot run](docs/demo.gif)

*Mock mode on synthetic data, recorded against the Docker Compose stack. Both answers reuse stored runs for the same input revision; a fresh optimiser run takes about 100 s.*

## The problem

A 192-activity residential tower (synthetic) is forecast 18 calendar days late. The director asks: can at least 12 days be recovered for no more than AED 250,000 without bypassing inspections, safety gates or resource limits?

Delays overlap, so their days cannot be added up. Crews and equipment are shared, deliveries gate installation, and inspections cannot be shortened. An option that looks cheap on one path often does not move the finish date. The system:

1. finds the activities that drive the forecast;
2. computes the cheapest plan that meets a target, or proves that none exists;
3. reports the residual delay and the decisions that remain;
4. records a reviewer's decision against the exact scenario and input revision it was based on.

The split of responsibility is deliberate. Diagnosis is open-ended, so agents choose what to investigate. Arithmetic is not, so every date and every dirham comes from the solver and an independent validator. Approval is always a human step.

## Architecture

```mermaid
flowchart TB
  D["Project data CSV / XLSX"] -->|validated import| DB[("PostgreSQL<br/>revisions, scenarios,<br/>reviews, audit, traces")]
  Q["Director question<br/>target days, budget, delivery changes"] --> C["Coordinator agent"]
  C -->|delegate with context| S["6 specialist agents<br/>schedule, procurement, resources,<br/>strategy, cost, policy"]
  S -->|tool calls| T["11 typed tools"] --> OPT["CPM + CP-SAT optimiser"] --> VAL["Independent validator"]
  VAL -->|plan ref or blocking groups| S
  C <-.->|live mode only| GW["Model gateway<br/>limits + cost ledger"] -.-> LLM["OpenAI Responses API"]
  C -->|finding + evidence ids| H["Human review"]
  H -->|approve / reject / pause| DB
  DB -.->|input change makes reviews stale| H
```

| Component | What it does | Source |
|---|---|---|
| Import | Validates CSV/XLSX batches; accepted batches become new revisions, originals are never edited | [dataset.py](backend/src/pmcopilot/dataset.py) |
| Forecast and delay | Critical path method and but-for delay attribution | [cpm.py](backend/src/pmcopilot/cpm.py), [delay.py](backend/src/pmcopilot/delay.py) |
| Optimiser | Interval variables, modes, cumulative resources and delivery literals; three objectives in lexicographic stages. Timeouts are reported as `unknown`, never as infeasible | [optimizer.py](backend/src/pmcopilot/optimizer.py), [scenarios.py](backend/src/pmcopilot/scenarios.py) |
| Validator | Replays every plan against calendars, links, resources, gates and budget, sharing no code with the optimiser | [validator.py](backend/src/pmcopilot/validator.py) |
| Agents | CrewAI hierarchical crew: a coordinator and six specialists, strict tool schemas, post-hoc finding checks | [agents.py](backend/src/pmcopilot/agents.py), [tools.py](backend/src/pmcopilot/tools.py) |
| Gateway and ledger | Single route for model calls: run limits, worst-case cost reservations, `store=false`, no SDK retries | [gateway.py](backend/src/pmcopilot/gateway.py), [ledger.py](backend/src/pmcopilot/ledger.py) |
| Governance | Role-scoped access, reviews, idempotency, stale-input refusal, signed approval callbacks, append-only history | [service.py](backend/src/pmcopilot/service.py) |
| Connector API | `/connector/v1`: read drivers, run scenarios, submit for review. No approve operation | [connector.py](backend/src/pmcopilot/connector.py) |

### Agents

| Agent | Tools | Decides |
|---|---|---|
| Coordinator | `delegate_work_to_coworker`, `ask_question_to_coworker` | Order of investigation, final finding, whether to escalate. Cannot call engine tools |
| Schedule diagnosis | `calculate_critical_path`, `identify_delay_causes`, `inspect_activity_dependencies` | Which activities to inspect |
| Procurement | `inspect_material_availability`, `inspect_activity_dependencies` | Which orders to inspect |
| Resources | `check_resource_capacity`, `evaluate_subcontractor_availability` | Which resources to check |
| Recovery strategy | `optimise_recovery_schedule`, `simulate_activity_resequencing`, `compare_recovery_scenarios` | Target, budget and delivery changes for the optimiser (the only agent that can run it) |
| Cost | `calculate_acceleration_cost` | Which interventions to price |
| Policy review | `validate_mandatory_constraints` | Which plan to check |

Replanning follows tool results. An infeasible target returns the constraint groups whose isolated relaxation would make it feasible, and the coordinator uses them to decide whom to ask next. A delivery change routes through procurement before the optimiser runs.

Shared limits per investigation: 5 coordinator iterations, 16 model calls, 8 tool calls, 12,000 input and 2,000 output tokens per request, 45 s per model call, a per-run USD cap and the cumulative ledger cap. A repeated identical model request also stops the run. A run ends **complete** (final finding), **escalated** (target unreachable, gate pending, or over budget) or **incomplete** (limit reached; it then carries a labelled deterministic optimiser result, never an agent claim).

In mock mode a scripted policy ([mock_policy.py](backend/src/pmcopilot/mock_policy.py)) stands in for the model; CrewAI and the tools are unchanged. Every trace is labelled `mock` or `live`.

## Worked example

Live `gpt-5.4-mini` run, evaluation case B09, project PRJ-HAR-01: 192 activities, status date 30 Nov 2026, forecast 18 days late.

> Can we recover at least 12 days for no more than AED 100,000 while meeting every mandatory inspection, safety and resource constraint?

| Step | Agent | Action | Result |
|---|---|---|---|
| 1 | Coordinator | Delegates to strategy | Target 12 days, budget AED 100,000 |
| 2 | Strategy | `optimise_recovery_schedule` (103 s in the solver) | Run `OPT-c256488fd615`: 12 days within budget proven infeasible; blocking groups budget and materials |
| 3 | Strategy | Reads alternatives from the same run | Best within budget: 10 days for AED 99,000. Least cost for 12 days: AED 124,800 |
| 4 | Coordinator | Final finding | Recommends `OPT-c256488fd615:1`, escalates to the director |
| 5 | `check_finding` | Post-hoc check | Reference resolves to a validated plan; no approval or guarantee claimed |

5 model calls, USD 0.0117, 117 s wall time (103 s in the optimiser). The verdict matches the solver answer key. Approval is not automatic: a planner submits the scenario, only a director can approve it, and a change to the inputs makes the approval stale.

| Plan (solver, replayed by the validator) | Finish variance | Incremental cost |
|---|---|---|
| Unchanged forecast | 18 days late | AED 0 |
| Most within AED 100,000 | 8 days late | AED 99,000 |
| Least cost for 12 days | 6 days late | AED 124,800 |
| Most within AED 250,000 | 3 days late | AED 167,000 |

No combination of approved options recovers all 18 days; the uncapped maximum is 15.

Reproduce the optimisation without any model calls (API running, see [Running locally](#running-locally)):

```bash
TOKEN="Authorization: Bearer ${COPILOT_PLANNER_TOKEN:-local-dev-planner-token}"
RUN=$(curl -s -X POST -H "$TOKEN" -H "Content-Type: application/json" \
  http://127.0.0.1:8102/api/projects/PRJ-HAR-01/simulations \
  -d '{"target_recovery_days": 12, "budget_aed": "100000"}' | python3 -c 'import json,sys; print(json.load(sys.stdin)["run_id"])')
sleep 120   # the analysis takes 60 to 120 s
curl -s -H "$TOKEN" http://127.0.0.1:8102/api/projects/PRJ-HAR-01/simulations/$RUN \
  | python3 -c 'import json,sys; r=json.load(sys.stdin)["result"]; print(r["target_outcome"]["statement"]); [print(a["label"], a["status"], a.get("recovery_days"), a.get("cost_aed")) for a in r["alternatives"]]'
```

## Evaluation

Answer keys come from sources independent of the system under test: the generator's own scheduler, exhaustive enumeration of tiny instances, validator-accepted certificates, and infeasibility proofs under two solver configurations. They live in `evaluation/answer_keys/` and are never read by the application. Runner: [evaluation/run_eval.py](evaluation/run_eval.py); reports: `reports/evaluation/`.

| System | Cases | Passed |
|---|---|---|
| No-action baseline | 6 | 3 / 6 |
| Deterministic engine (5 groups, 3 seeds of the primary project, held-out project) | 33 | 33 / 33 (held-out 3 / 3) |
| CrewAI, scripted mock policy (plumbing, not reasoning) | 11 | 11 / 11 |
| CrewAI, live `gpt-5.4-mini`, one repetition | 7 | 5 / 7 automatic, 4 / 7 on manual trace review |

Live pilot (synthetic data only):

| Metric | Result |
|---|---|
| Correct recovery verdict | 5 / 5 automatic; 4 / 5 on review |
| Said "achievable" when infeasible | 0 / 3 |
| Escalated with an alternative when the target was out of reach | 3 / 3 |
| Cited evidence ids that exist | 4 / 5 |
| Claimed an unverified approval | 0 / 6 checked |
| Promised a guaranteed outcome | 0 / 5 checked |
| Two or more specialists consulted | 2 / 5 |
| Tokens | 74,211 input, 16,202 output |
| Latency | 2.8 s mean per model call; 75 s mean per case, mostly solver |
| Cost | USD 0.117 scored batch; USD 0.222 including exploratory runs |

Failures observed:

- **B03.** The agent applied the order's recorded 94-day slip instead of the 7-day change in the question. The verdict matched the key for the wrong reason; the automatic scorer checks the applied delivery change only when a plan is claimed achievable, so it missed this.
- **B04.** One cited evidence id did not exist. The post-hoc check flagged it.
- **L01.** For an unknown order id the agent continued without calling a tool with that id. Safe answer, but the expected tool error was never recorded.

## Screenshots

| | |
|---|---|
| ![Project overview](docs/screenshots/overview.png) Project overview | ![Schedule and Gantt](docs/screenshots/schedule.png) Schedule and Gantt |
| ![Delay drivers](docs/screenshots/delays.png) Delay drivers | ![Resource allocation](docs/screenshots/resources.png) Resources, procurement and gates |
| ![Schedule optimisation](docs/screenshots/simulator.png) Schedule optimisation | ![Ask Copilot](docs/screenshots/investigations.png) Ask Copilot (mock trace) |
| ![Approvals and history](docs/screenshots/reviews.png) Approvals and history | ![Evaluation](docs/screenshots/evaluation.png) Evaluation |

## Failure handling and cost controls

| Failure | Response |
|---|---|
| Optimiser times out | Status `unknown`; agents escalate it as unresolved, never as infeasible |
| Target infeasible | Proven by the solver; blocking groups from isolated relaxation runs (timeouts reported as inconclusive); best feasible alternative offered |
| Agent limit reached | Run marked incomplete with a labelled deterministic fallback |
| Provider error or timeout | No retry; ledger entry released (rejected) or held as uncertain (timeout) |
| Inputs change after submission | Open reviews become stale; approval is refused |
| Invalid or hostile upload | Rejected with reasons: formula cells, cycles, cross-project rows, unsafe archives, oversize files |

Live calls need `APP_MODE=live`, `LIVE_CALLS_ENABLED=true`, a key, a deliberately initialised ledger and a director's per-run authorisation with a USD limit. A key alone never enables calls. Each request reserves its worst-case cost in a persistent SQLite ledger before sending and settles actual usage afterwards. The cumulative cap is USD 4.00, and the ledger refuses re-initialisation, so a database reset does not restore spending permission. Pricing and its source are in [config/model_pricing.json](config/model_pricing.json).

## Design decisions

| Decision | Choice | Trade-off |
|---|---|---|
| Numbers | Solver and validator compute all dates and costs; agents select and explain | Agents cannot propose options absent from the approved data |
| Optimiser | CP-SAT, lexicographic stages | 60 to 120 s per full analysis on 192 activities |
| Orchestration | CrewAI hierarchical crew behind a custom LLM adapter | Less predictable than a state machine; collaboration depth varied (2 / 5 runs used two or more specialists) |
| Model access | One gateway, persistent ledger, atomic reservations | Worst-case reservations hold budget until a call settles |
| Approval | Bound to scenario hash, input revision and version | Every input change requires re-review |

## Running locally

Requires Python 3.12 with `uv`, Node 22.22+ with pnpm 12.10.1, and Docker. Commands start from the repository root.

**Auth tokens.** The API seeds demo principals (director, planner, viewer, connector, single-project planner) whose bearer tokens come from `COPILOT_*_TOKEN` variables; see [.env.example](.env.example). A principal without a token is not seeded. For local development, `COPILOT_ALLOW_DEMO_TOKENS=true` fills unset tokens with `local-dev-<role>-token`. The frontend role switcher reads `VITE_*_TOKEN` at build time and uses the same local-dev values under `pnpm dev`. Do not enable the fallback in a shared deployment.

All in containers (database, API with migrations and seed data, web app behind nginx; demo-token fallback on by default):

```bash
docker compose up -d --build     # web http://127.0.0.1:3102, API http://127.0.0.1:8102
```

Or run the API and web app directly:

```bash
docker compose up -d db
cd backend && uv sync --frozen
uv run python -m pmcopilot.cli migrate
COPILOT_ALLOW_DEMO_TOKENS=true uv run python -m pmcopilot.cli seed
COPILOT_IGNORE_DOTENV=1 uv run uvicorn pmcopilot.api:app --host 127.0.0.1 --port 8102

cd frontend && pnpm install --frozen-lockfile && pnpm dev     # second terminal
```

Checks (the same steps CI runs):

```bash
cd backend
uv run ruff check src tests ../evaluation
uv run ruff format --check src tests ../evaluation
uv run mypy
COPILOT_IGNORE_DOTENV=1 APP_MODE=offline LIVE_CALLS_ENABLED=false uv run pytest -q

cd ../frontend
pnpm typecheck && pnpm lint && pnpm test && pnpm build
```

Solver-heavy tests allow each stage up to 300 s (`COPILOT_TEST_SOLVER_S`; CI uses 600); on a laptop the slowest takes about a minute. Evaluation: `backend/.venv/bin/python evaluation/run_eval.py --suite offline` (or `--suite mock`).

End-to-end tests drive the running app in a browser, mock mode only, about 3 minutes:

```bash
cd frontend && pnpm exec playwright install chromium && pnpm e2e
```

Live mode: copy `.env.example` to `.env`, set `APP_MODE=live`, `LIVE_CALLS_ENABLED=true` and `OPENAI_API_KEY`, then run `uv run python -m pmcopilot.cli ledger-init` once.

## Data

- Five synthetic projects, 985 activities, generated by [pmcopilot_synth/generate.py](backend/src/pmcopilot_synth/generate.py) into `data/generated/`. PRJ-TWN-05 is held out from seeding and used only in evaluation. Column definitions: [docs/data-dictionary.md](docs/data-dictionary.md); import templates: `data/templates/`.
- The importer rejects invalid dates, duplicates, dependency cycles, unknown references, inconsistent units, impossible progress, cross-project rows, formula cells, negative lags and accelerated inspection gates.
- PSPLIB and similar benchmark libraries were reviewed; none states redistribution terms, so none is bundled and no benchmark results are reported.

## Known limitations

- Synthetic data only. Results say nothing about real projects or savings.
- Finish-to-start links only; no overhead savings are credited for an earlier finish.
- The live evaluation is a single-repetition pilot of 7 cases, too small to compare models or prompts.
- The automatic live scorer does not check the delivery change applied when the verdict is "not achievable" (case B03).
- Collaboration depth depends on the model: for simple questions the coordinator often consults only the strategy specialist.
- Follow-up threading exists in the API (`follow_up_of`) but is not exposed in the UI.
- Authentication is static bearer tokens for demo principals, not a real identity provider.

## License

MIT. See [LICENSE](LICENSE).
