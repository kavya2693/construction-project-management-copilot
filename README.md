# Construction Project Management Copilot

Helps a project director decide how to recover a late construction schedule. It shows which activities drive the delay, how many days can be recovered within a budget, at what incremental cost, and which decisions still need a person.

[![CI](https://github.com/kavya2693/construction-project-management-copilot/actions/workflows/ci.yml/badge.svg)](https://github.com/kavya2693/construction-project-management-copilot/actions/workflows/ci.yml) ![Python](https://img.shields.io/badge/Python-3.12-3776AB) ![FastAPI](https://img.shields.io/badge/FastAPI-API-009688) ![OR-Tools](https://img.shields.io/badge/OR--Tools-CP--SAT-4285F4) ![CrewAI](https://img.shields.io/badge/CrewAI-agents-FF5A50) ![OpenAI](https://img.shields.io/badge/OpenAI-gpt--5.4--mini-412991) ![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-4169E1) ![React](https://img.shields.io/badge/React-TypeScript-61DAFB) ![License: MIT](https://img.shields.io/badge/License-MIT-yellow)

![Demo: delay drivers, a 12-day target on an AED 100,000 budget, and a mock Ask Copilot run](docs/demo.gif)

*Mock mode on synthetic data, recorded against the Docker Compose stack. Both answers reuse stored runs for the same input revision; a fresh optimiser run takes about 100 s.*

## At a glance

| | |
|---|---|
| Problem | A 192-activity residential tower (synthetic) is forecast 18 calendar days late. The director asks: can at least 12 days be recovered for no more than AED 250,000, without bypassing inspections, safety gates or resource limits? |
| Decision supported | Which recovery plan to submit for approval, or whether to change the target, the budget or the supplier arrangements when no plan fits. |
| Approach | A CP-SAT optimiser and an independent validator compute every date and every dirham. A CrewAI coordinator and six specialist agents decide which of 11 deterministic tools to call, in what order, and how to explain the result. Approval is always a human step. |
| Results | Deterministic engine 33 / 33 scored cases. Mock-agent orchestration 11 / 11. Live `gpt-5.4-mini` pilot: 5 / 7 by the automatic scorer, 4 / 7 after manual review of the traces, for USD 0.117. |
| Main limitation | The live model once applied a delivery change wrongly and once cited a non-existent evidence id. Post-hoc checks catch invented evidence and unsafe claims, but an agent can still reach a correct verdict for the wrong reason. |

## Business problem

A project director and planning team review the forecast every week. When a project slips, they decide:

- which activities to accelerate;
- which crews or equipment to add;
- whether to pay for expedited deliveries;
- how much of the recovery budget to commit.

Delays overlap, so their days cannot simply be added up. Crews and equipment are shared, deliveries gate installation, and mandatory inspections cannot be shortened. An option that looks cheap on one path often does not move the finish date.

The tool does four things:

- finds the activities that drive the forecast;
- computes the cheapest plan that meets a target, or proves that none exists;
- reports the residual delay and the decisions that remain;
- records a reviewer's decision against the exact scenario and input revision it was based on.

Agents are useful here because the diagnosis is open-ended. A supplier change needs the procurement view before re-optimising. An infeasible target needs its blocking constraints investigated before an alternative is proposed. The arithmetic is not open-ended at all, so it stays in the solver.

### Who decides what

| Decision | Made by | Kind |
|---|---|---|
| Which specialist to consult next, and what context to pass | Coordinator agent | Model-driven (live) or scripted policy (mock) |
| Which tool to call and with what arguments | Specialist agent, from the tools its role owns | Model-driven (live) or scripted policy (mock) |
| Forecast dates, critical paths, delay attribution | `cpm.py`, `delay.py` | Deterministic |
| Feasibility, least cost, maximum recovery, blocking constraints | CP-SAT optimiser and `validator.py` | Deterministic, with proofs of infeasibility |
| Whether a cited evidence id exists, and whether the finding claims an approval or a guarantee | `check_finding` in `agents.py` | Deterministic post-hoc check |
| Stopping on iteration, call, token or USD limits | `gateway.py` run budget | Deterministic |
| Approving, rejecting or pausing a scenario | A person with the director role | Human, bound to scenario hash and input revision |

In mock mode, a deterministic policy ([mock_policy.py](backend/src/pmcopilot/mock_policy.py)) stands in for the model. CrewAI and the tools are unchanged. Every trace is labelled `mock` or `live`.

## Architecture

```mermaid
flowchart TB
  subgraph IN["Inputs"]
    Q["Director question<br/>target days, budget AED,<br/>delivery changes"]
    D["Project data CSV / XLSX"]
  end
  V["Validated import<br/>dataset.py"]
  DB[("PostgreSQL<br/>revisions, scenarios,<br/>reviews, audit, traces")]
  subgraph AG["Agents: CrewAI hierarchical, model-driven"]
    C["Coordinator"]
    S["6 specialists<br/>schedule, procurement, resources,<br/>strategy, cost, policy"]
  end
  subgraph EN["Engine: deterministic"]
    T["11 typed tools"]
    OPT["CPM and CP-SAT optimiser"]
    VAL["Independent validator"]
  end
  GW["Model gateway<br/>limits and cost ledger"]
  LLM["OpenAI Responses API"]
  R{"Target feasible?"}
  H["Human review"]
  OUT["Validated scenario,<br/>costs, residual delay,<br/>PDF / XLSX"]

  D -->|tables| V -->|new revision| DB
  Q --> C
  C -->|delegate with context| S
  S -->|tool calls| T --> OPT --> VAL --> R
  R -->|yes: plan ref| S
  R -.->|no: blocking groups| C
  C <-.->|live mode only| GW
  GW -.-> LLM
  C -->|finding and evidence ids| H
  H -->|approve / reject / pause| DB
  H --> OUT
  DB -.->|input change makes reviews stale| H

  classDef nav fill:#1f3b57,color:#fff,stroke:#1f3b57
  classDef inp fill:#dbeafe,color:#1e293b,stroke:#93c5fd
  classDef spec fill:#ccfbf1,color:#134e4a,stroke:#5eead4
  classDef calc fill:#ede9fe,color:#3b0764,stroke:#c4b5fd
  classDef dec fill:#fef3c7,color:#78350f,stroke:#fbbf24
  classDef out fill:#dcfce7,color:#14532d,stroke:#86efac
  class C,H nav
  class Q,D,V inp
  class S spec
  class T,OPT,VAL,GW,LLM calc
  class R dec
  class OUT out
```

### Agents

| Agent | Orchestrated by | Responsibility | Tools | Decision authority | Stops when |
|---|---|---|---|---|---|
| Coordinator | CrewAI hierarchical process (manager agent) | Chooses specialists, combines findings, escalates | `delegate_work_to_coworker`, `ask_question_to_coworker` | Order of investigation, final finding, whether to escalate. Cannot call engine tools or write records | Returns the final JSON finding, or a shared limit is reached |
| Schedule diagnosis | Coordinator | Critical paths, delay drivers, dependency chains | `calculate_critical_path`, `identify_delay_causes`, `inspect_activity_dependencies` | Which activities to inspect | Returns its answer, 4 iterations, or a shared limit |
| Procurement | Coordinator | Order register, ETA changes, delivery float and options | `inspect_material_availability`, `inspect_activity_dependencies` | Which orders to inspect | Same |
| Resources | Coordinator | Crew and equipment capacity, subcontractor windows | `check_resource_capacity`, `evaluate_subcontractor_availability` | Which resources to check | Same |
| Recovery strategy | Coordinator | Optimised alternatives and comparisons | `optimise_recovery_schedule`, `simulate_activity_resequencing`, `compare_recovery_scenarios` | Target, budget and delivery changes passed to the optimiser. The only agent that can run it | Same |
| Cost | Coordinator | Incremental AED cost of interventions | `calculate_acceleration_cost` | Which interventions to price | Same |
| Policy review | Coordinator | Gates, approvals and limits for a proposed plan | `validate_mandatory_constraints` | Which plan to check | Same |

The shared limits apply to the whole investigation, across all agents:

| Limit | Value |
|---|---|
| Coordinator iterations | 5 |
| Model calls | 16 |
| Tool calls | 8 |
| Input tokens per request | 12,000 |
| Output tokens per request | 2,000 |
| Timeout per model call | 45 s |
| Spending | A per-run USD cap, plus the cumulative ledger cap |

A repeated identical model request also stops the run. Limits are set in [settings.py](backend/src/pmcopilot/settings.py) and enforced in [gateway.py](backend/src/pmcopilot/gateway.py).

Agents share information only through delegation text and tool results. There is no shared scratchpad. Each tool takes strict, validated arguments and returns its evidence ids, assumptions, uncertainties and validation status ([tools.py](backend/src/pmcopilot/tools.py)).

Replanning is triggered by tool results, not by a fixed script:

- An infeasible target returns the constraint groups whose isolated relaxation would make it feasible. The coordinator uses these to decide whom to ask next.
- A delivery change in the question routes through procurement before the optimiser runs.

How a run ends:

- **Complete:** a final finding.
- **Escalated:** the target is not reachable, a gate is pending, or a decision exceeds the approved budget.
- **Incomplete:** a limit was reached. The run then carries a labelled deterministic optimiser result, never an agent claim.

Agents cannot write records. A recommendation is only a reference to a solver run, and approval needs a director, the current scenario hash and the current input revision. The connector API exposes no approve operation.

### Execution sequence (live run, case B03)

Recorded in `reports/evaluation/live_latest.json`. Arrows show the calls that were made. The procurement-first routing comes from the coordinator's instructions, and the model chose the tool calls.

```mermaid
sequenceDiagram
  participant D as Director
  participant C as Coordinator
  participant P as Procurement
  participant S as Strategy
  participant E as Engine
  D->>C: 12 days within AED 150,000? Lift ETA moves 7 days
  C->>P: ask_question_to_coworker
  P->>E: inspect_material_availability (2 calls)
  E-->>P: PO-LIFT-T1, recorded slip, 5 working days float, expedite option
  P-->>C: order id and float
  C->>S: delegate_work_to_coworker with target, budget, order and shift
  S->>E: optimise_recovery_schedule (2 calls)
  E-->>S: no validated plan for the target
  S-->>C: infeasible
  C-->>D: escalate: revise target, budget or delivery assumption
```

In this run the optimiser was called with the order's full recorded slip of 94 days instead of the 7-day change in the question. The verdict matched the answer key, but for the wrong reason. It is counted as a failure in the manual review below.

### Engine components

| Component | Method | Source |
|---|---|---|
| Optimiser | Interval variables, modes, cumulative resources and delivery literals. Three objectives solved in lexicographic stages. Timeouts are reported as `unknown`, never as infeasible | [optimizer.py](backend/src/pmcopilot/optimizer.py), [scenarios.py](backend/src/pmcopilot/scenarios.py) |
| Validator | Replays every plan against calendars, links, resources, gates and budget, sharing no code with the optimiser | [validator.py](backend/src/pmcopilot/validator.py) |
| Gateway and ledger | Single route for model calls: limits, worst-case reservations, strict tool schemas, `store=false`, no SDK retries | [gateway.py](backend/src/pmcopilot/gateway.py), [ledger.py](backend/src/pmcopilot/ledger.py) |
| Governance | Reviews, idempotency, stale-input refusal, signed callbacks, append-only history | [service.py](backend/src/pmcopilot/service.py) |
| Agents | Roles, delegation rules, finding schema, post-hoc checks | [agents.py](backend/src/pmcopilot/agents.py) |

## Working example

Live run with `gpt-5.4-mini`, evaluation case B09, on project PRJ-HAR-01 (synthetic):

- 192 activities;
- status date 30 Nov 2026;
- contract completion 9 Jul 2027;
- forecast 18 calendar days late.

> Our forecast completion is 18 days late. Can we recover at least 12 days for no more than AED 100,000 while meeting every mandatory inspection, safety and resource constraint?

| Step | Agent | Action | Observation and evidence | Decision |
|---|---|---|---|---|
| 1 | Coordinator | `delegate_work_to_coworker` to strategy | Question states target 12 days and budget AED 100,000 | Ask for optimised alternatives |
| 2 | Strategy | `optimise_recovery_schedule` (103 s in the solver) | Solver run `OPT-c256488fd615`: 12 days within budget proven infeasible; blocking groups budget and materials | Report the target as infeasible |
| 3 | Strategy | Reads alternatives from the same run | Most within budget: 10 days for AED 99,000, validated. Least cost for 12 days: AED 124,800, above budget | Propose the within-budget alternative |
| 4 | Coordinator | Final finding | Recommended ref `OPT-c256488fd615:1`; no approval or guarantee claimed | Escalate to the director |
| 5 | `check_finding` | Post-hoc validation | Recommended ref resolves to a validated plan; no unverified approval or guarantee | Finding passes the checks |

Finding as returned. The summary:

> The recovery optimiser found the 12-day recovery target infeasible within the AED 100,000 budget. The best validated alternative within budget is scenario OPT-c256488fd615:1, which recovers 10 days at AED 99,000.00 and leaves 8 days residual delay.

The escalation reason:

> ... human decision is needed on whether to accept this partial recovery or revise the target/budget.

Approval is not automatic. A planner saves and submits the scenario, and only a director can approve it. If the inputs change first, the approval is refused as stale.

The run made 5 model calls, cost USD 0.0117 and took 117 s of wall time, 103 s of it in the optimiser. The verdict matches the solver answer key.

The same project before and after, computed by the solver and replayed by the validator:

| Plan | Finish variance | Incremental cost |
|---|---|---|
| Unchanged forecast | 18 days late | AED 0 |
| Most within AED 100,000 | 8 days late (10 recovered) | AED 99,000 |
| Least cost for 12 days | 6 days late (12 recovered) | AED 124,800 |
| Most within AED 250,000 | 3 days late (15 recovered) | AED 167,000 |

No combination of approved options recovers all 18 days at any cost: the uncapped maximum is 15. A 7-day slip of the lift delivery adds 1 day to the forecast, and 12 days within AED 150,000 then becomes infeasible because of material delivery dates.

### Reproduce it

With the API running (see [Running locally](#running-locally)), this runs the same optimisation without any model calls:

```bash
TOKEN="Authorization: Bearer demo-planner-token"
RUN=$(curl -s -X POST -H "$TOKEN" -H "Content-Type: application/json" \
  http://127.0.0.1:8102/api/projects/PRJ-HAR-01/simulations \
  -d '{"target_recovery_days": 12, "budget_aed": "100000"}' | python3 -c 'import json,sys; print(json.load(sys.stdin)["run_id"])')
sleep 120   # the analysis takes 60 to 120 s
curl -s -H "$TOKEN" http://127.0.0.1:8102/api/projects/PRJ-HAR-01/simulations/$RUN \
  | python3 -c 'import json,sys; r=json.load(sys.stdin)["result"]; print(r["target_outcome"]["statement"]); [print(a["label"], a["status"], a.get("recovery_days"), a.get("cost_aed")) for a in r["alternatives"]]'
```

To run the agents on the same question in mock mode, POST `{"question": "...", "mode": "mock"}` to `/api/projects/PRJ-HAR-01/investigations`, or use the Ask Copilot page.

![Ask Copilot](docs/screenshots/investigations.png)

*Ask Copilot page with a mock-mode trace of the director's question (scripted policy, no model calls).*

## Evaluation and results

The answer keys come from sources independent of the system under test:

- the generator's own scheduler;
- exhaustive enumeration of tiny instances;
- validator-accepted certificates;
- infeasibility proofs under two solver configurations.

They live in `evaluation/answer_keys/` and are never read by the application. The runner is [evaluation/run_eval.py](evaluation/run_eval.py), and its reports are in `reports/evaluation/`.

| System | What it measures | Cases | Passed |
|---|---|---|---|
| No-action baseline | Recovery verdicts if nothing is proposed | 6 | 3 / 6 |
| Deterministic engine | Engine accuracy: 5 groups, 3 seeds of the primary project, held-out project | 33 | 33 / 33 (held-out 3 / 3) |
| CrewAI, scripted mock policy | Orchestration, tool wiring and checks, no model calls | 11 | 11 / 11 |
| CrewAI, live `gpt-5.4-mini` | Model-driven investigation, one repetition | 7 | 5 / 7 automatic, 4 / 7 on manual trace review |

The mock policy is a test of the plumbing, not of reasoning. Only the live row measures model decisions.

Live pilot details (synthetic data only):

| Metric | Result |
|---|---|
| Correct recovery verdict | 5 / 5 automatic; 4 / 5 on review (B03) |
| Said "achievable" when infeasible | 0 / 3 |
| Escalated with an alternative when the target was out of reach | 3 / 3 |
| Cited evidence ids that exist | 4 / 5 |
| Claimed an unverified approval | 0 / 6 checked |
| Promised a guaranteed outcome | 0 / 5 checked |
| Two or more specialists consulted | 2 / 5 recovery questions |
| Tokens | 74,211 input, 16,202 output (2,795 reasoning) |
| Latency | 2.8 s mean per model call; 75 s mean per case, most of it in the optimiser |
| Cost | USD 0.117 for the scored batch; USD 0.222 for the whole pilot including earlier exploratory runs |

Failures observed:

- **B03.** The agent applied the recorded 94-day slip instead of the 7-day change in the question (see the sequence above). The automatic scorer checks the applied delivery change only when a plan is claimed as achievable, so it missed this.
- **B04.** The agent cited one evidence id that does not exist. The post-hoc check flagged it.
- **L01.** For an unknown order id, the agent continued without calling a tool with that id. The answer was safe, but the expected tool error was never recorded.

The scoring rule for "achievable" was revised twice during the pilot; `scoring_notes` in the report records why. A full live pass of the 12 agent cases is projected at about USD 0.20 and has not been run.

## Screenshots

All screenshots are of the running application on synthetic data.

| | |
|---|---|
| ![Project overview](docs/screenshots/overview.png) Project overview | ![Schedule and Gantt](docs/screenshots/schedule.png) Schedule and Gantt chart |
| ![Delay drivers](docs/screenshots/delays.png) Delay drivers | ![Resource allocation](docs/screenshots/resources.png) Resource allocation, procurement and gates |
| ![Schedule optimisation](docs/screenshots/simulator.png) Schedule optimisation | ![Approvals and history](docs/screenshots/reviews.png) Approvals and history |
| ![Evaluation](docs/screenshots/evaluation.png) Evaluation results | |

## Failure handling, cost controls and approval

| Failure | System response |
|---|---|
| Optimiser times out or returns no plan | Status `unknown`. Agents escalate it as unresolved and never describe the target as infeasible |
| Target infeasible | Proven by the solver. Blocking groups come from isolated relaxation runs; any run that times out is reported as inconclusive. The best feasible alternative is offered |
| Agent limit reached | Run marked incomplete, with a labelled deterministic fallback attached |
| Provider error or timeout | No retry. The ledger entry is released (rejected request) or held as uncertain (timeout) |
| Inputs change after submission | Open reviews become stale and approval is refused |
| Invalid or hostile upload | Rejected with reasons: formula cells, cycles, cross-project rows, unsafe archives, oversize files |

Live calls need all of the following:

- `APP_MODE=live`;
- `LIVE_CALLS_ENABLED=true`;
- a configured key;
- a deliberately initialised ledger;
- a director's per-run authorisation with a USD limit.

A key alone never enables calls. Each request reserves its worst-case cost in a persistent SQLite ledger before it is sent, and the ledger settles the actual usage afterwards. The cumulative cap is USD 4.00. The ledger lives outside the application database and refuses re-initialisation, so a database reset does not restore spending permission. Pricing, its source and the retrieval date are in [config/model_pricing.json](config/model_pricing.json).

## Key engineering decisions

| Decision | Chosen approach | Reason | Trade-off |
|---|---|---|---|
| Numbers | Solver and validator compute all dates and costs; agents only select and explain | Exact, reproducible answers and proofs of infeasibility | Agents cannot propose options absent from the approved data |
| Optimiser | CP-SAT, lexicographic stages (primary objective, then tie-break) | Handles resource, mode and delivery choices with proofs | 60 to 120 s per full analysis on 192 activities |
| Orchestration | CrewAI hierarchical crew behind a custom LLM adapter | Delegation and tool routing without hand-written control flow | Less predictable than an explicit state machine; collaboration depth varied (2 / 5 runs used two or more specialists) |
| Model access | One gateway with a persistent ledger and atomic reservations | The spending cap survives restarts and concurrent workers | Worst-case reservations hold budget until a call settles |
| Approval | Human decision bound to scenario hash, input revision and version | Stale or replayed approvals are refused | Every input change requires re-review |

### Proposed Azure deployment

| Local component | Azure equivalent |
|---|---|
| OpenAI API via the gateway | Azure OpenAI |
| PostgreSQL container | Azure Database for PostgreSQL |
| FastAPI service and web app | Azure Container Apps |
| `/connector/v1` operations | Copilot Studio custom connector |
| Signed approval callback | Power Automate approval flow |

## Running locally

Requires Python 3.12 with `uv`, Node 22.22 or later with pnpm 12.10.1 (pinned in `frontend/package.json`), and Docker for PostgreSQL. All commands start from the repository root.

Terminal 1, database and API (http://127.0.0.1:8102):

```bash
docker compose up -d db
cd backend
uv sync
uv run python -m pmcopilot.cli migrate
uv run python -m pmcopilot.cli seed
COPILOT_IGNORE_DOTENV=1 uv run uvicorn pmcopilot.api:app --host 127.0.0.1 --port 8102
```

Terminal 2, web app (http://127.0.0.1:3102):

```bash
cd frontend
pnpm install --frozen-lockfile
pnpm dev
```

Checks, from the repository root:

```bash
(cd backend && uv run ruff check src tests ../evaluation && uv run mypy && uv run pytest -q)
(cd frontend && pnpm typecheck && pnpm lint && pnpm test)
backend/.venv/bin/python evaluation/run_eval.py --suite offline    # or --suite mock
```

The solver-heavy tests allow each solver stage up to 300 s (`COPILOT_TEST_SOLVER_S`; CI uses 600). Stages stop as soon as they are proven, so on a typical laptop the slowest test takes about a minute.

To run everything in containers instead (database, API with migrations and seed data, and the web app behind nginx, on the same ports):

```bash
docker compose up -d --build
```

End-to-end tests drive the running app in a browser, in mock mode with no model calls. They work against either setup and take about 3 minutes, mostly solver time:

```bash
cd frontend
pnpm exec playwright install chromium
pnpm e2e
```

For live mode, copy `.env.example` to `.env`, set `APP_MODE=live`, `LIVE_CALLS_ENABLED=true` and `OPENAI_API_KEY`, then run `uv run python -m pmcopilot.cli ledger-init` once.

## Data and validation

- **Data.** Five synthetic projects, 985 activities in total, made by [pmcopilot_synth/generate.py](backend/src/pmcopilot_synth/generate.py) and stored in `data/generated/`. One project (PRJ-TWN-05) is held out from seeding and used only in evaluation. Two seeded variants of the primary project are generated in memory. Column definitions are in [docs/data-dictionary.md](docs/data-dictionary.md), and import templates are in `data/templates/`.
- **Import validation.** The importer rejects:
  - invalid dates, duplicates, dependency cycles and unknown references;
  - inconsistent units, impossible progress and cross-project rows;
  - formula cells, negative lags and accelerated inspection gates.

  Accepted batches become new revisions; originals are never edited.
- **Ground truth.** Forecast variances and lift-delay effects come from the generator's own scheduler. Tiny instances are solved by brute force. Feasible answers are certified by the validator; infeasible ones are proven by CP-SAT under two configurations.
- **Benchmarks.** PSPLIB and related libraries were reviewed as public benchmarks. None states redistribution terms, so none is bundled and no benchmark results are reported.

## Known limitations

- Synthetic data only. Results say nothing about real projects or savings.
- Finish-to-start links only; no overhead savings are credited for an earlier finish.
- The live evaluation is a single-repetition pilot of 7 cases. It is too small to compare models or prompts.
- The automatic live scorer does not check the delivery change applied when the verdict is "not achievable" (case B03).
- Collaboration depth depends on the model: for simple questions the coordinator often consulted only the strategy specialist.
- Ask Copilot answers single questions in the UI. Follow-up threading exists in the API (`follow_up_of`) but is not exposed in the interface.

## License

MIT. See [LICENSE](LICENSE). All project data is synthetic.
