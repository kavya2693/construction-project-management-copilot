# Construction Project Management Copilot

Schedule optimisation and project intelligence for a delayed construction project: which activities drive the delay, how many days can be recovered within a budget, at what incremental cost, and what still needs a human decision.

![Python](https://img.shields.io/badge/Python-3.12-3776AB) ![FastAPI](https://img.shields.io/badge/FastAPI-API-009688) ![OR-Tools](https://img.shields.io/badge/OR--Tools-CP--SAT-4285F4) ![CrewAI](https://img.shields.io/badge/CrewAI-agents-FF5A50) ![OpenAI](https://img.shields.io/badge/OpenAI-gpt--5.4--mini-412991) ![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-4169E1) ![React](https://img.shields.io/badge/React-TypeScript-61DAFB) ![License: MIT](https://img.shields.io/badge/License-MIT-yellow)

![Schedule optimisation](docs/screenshots/simulator.png)

## At a glance

| | |
|---|---|
| Problem | A 192-activity residential tower (synthetic) is forecast 18 calendar days late. The director asks whether at least 12 days can be recovered for no more than AED 250,000 without bypassing inspections, safety gates or resource limits. |
| Approach | A CP-SAT model with an independent validator computes every date and every dirham. A CrewAI coordinator and six specialists decide which deterministic tools to call and explain the result. Approval is always a human step. |
| Results | Deterministic engine: 33 of 33 scored cases. Mock-agent orchestration: 11 of 11. Live gpt-5.4-mini pilot: 5 of 7 by the automatic scorer and 4 of 7 on manual review of the traces, for USD 0.117. |
| Limitations | The live model can apply a delivery change wrongly or cite a non-existent evidence id. Recommendations are re-checked automatically, but an agent can still reach a correct verdict for the wrong reason. |

## Business problem

A project director and planning team review the forecast every week. When a project slips, they must decide which activities to accelerate, which crews or equipment to add, whether to pay for expedited deliveries, and how much of the recovery budget to commit.

The difficulty is that delays overlap, so they cannot be summed. Resources are shared, deliveries gate installation, and mandatory inspections cannot be shortened. A choice that looks cheap on one path often does not move the finish date. This tool:

- finds the activities that actually drive the forecast;
- computes the cheapest plan that meets a target, or proves that none exists;
- shows the residual delay and the decisions that remain;
- records a reviewer's decision against the exact scenario and input revision it was based on.

## Architecture

```mermaid
flowchart TB
  subgraph IN["Inputs"]
    Q["Director question<br/>target days, budget AED,<br/>delivery changes"]
    D["Project data CSV / XLSX<br/>activities, links, calendars, progress,<br/>resources, orders, gates, costs"]
  end
  subgraph ING["Ingestion (deterministic)"]
    V["Validated import<br/>dataset.py"]
    DB[("PostgreSQL<br/>revisions, scenarios,<br/>reviews, audit, traces")]
  end
  subgraph AG["Agents (CrewAI hierarchical, model-driven)"]
    C["Coordinator<br/>agents.py"]
    S1["Schedule diagnosis"]
    S2["Procurement"]
    S3["Resources"]
    S4["Recovery strategy"]
    S5["Cost"]
    S6["Policy review"]
  end
  subgraph EN["Engine (deterministic)"]
    T["11 typed tools<br/>tools.py"]
    CPM["CPM and delay analysis<br/>cpm.py, delay.py"]
    OPT["CP-SAT optimiser<br/>optimizer.py"]
    VAL["Independent validator<br/>validator.py"]
    R{"Target feasible<br/>within budget?"}
  end
  GW["Model gateway<br/>gateway.py: mock or live,<br/>shared limits, cost ledger"]
  LLM["OpenAI Responses API<br/>gpt-5.4-mini"]
  H["Human review<br/>versioned, hash-bound decision"]
  OUT["Outputs<br/>validated scenario, cost lines,<br/>residual delay, PDF / XLSX"]

  D -->|tables| V -->|accepted revision| DB
  V -.->|rejected rows with reasons| D
  Q --> C
  C <-->|tool calls and replies| GW
  GW -->|live mode only| LLM
  C -->|delegate task + context| S1 & S2 & S3 & S4 & S5 & S6
  S1 & S2 & S3 & S4 & S5 & S6 -->|tool calls| T
  T --> CPM & OPT
  OPT -->|plan| VAL --> R
  R -->|yes: validated plan| S4
  R -.->|no: blocking groups from relaxation runs| C
  C -.->|limits reached: labelled deterministic fallback| OUT
  C -->|finding, evidence ids, scenario ref| H
  H -->|approve / reject / pause| DB
  H --> OUT
  DB -.->|input change invalidates open reviews| H

  classDef nav fill:#1f3b57,color:#fff,stroke:#1f3b57
  classDef inp fill:#dbeafe,color:#1e293b,stroke:#93c5fd
  classDef spec fill:#ccfbf1,color:#134e4a,stroke:#5eead4
  classDef calc fill:#ede9fe,color:#3b0764,stroke:#c4b5fd
  classDef dec fill:#fef3c7,color:#78350f,stroke:#fbbf24
  classDef out fill:#dcfce7,color:#14532d,stroke:#86efac
  class C,H nav
  class Q,D,V inp
  class S1,S2,S3,S4,S5,S6 spec
  class T,CPM,OPT,VAL,GW,LLM calc
  class R dec
  class OUT out
```

| Component | Responsibility | Tools or method | Source |
|---|---|---|---|
| Coordinator | Chooses the next specialist, combines findings, escalates | CrewAI manager agent with delegation | [agents.py](backend/src/recovery/agents.py) |
| Schedule diagnosis | Critical paths, delay drivers, dependency chains | `calculate_critical_path`, `identify_delay_causes`, `inspect_activity_dependencies` | [tools.py](backend/src/recovery/tools.py) |
| Procurement | Order register, ETA changes, delivery float and options | `inspect_material_availability`, `inspect_activity_dependencies` | [tools.py](backend/src/recovery/tools.py) |
| Resources | Crew and equipment capacity, subcontractor windows | `check_resource_capacity`, `evaluate_subcontractor_availability` | [tools.py](backend/src/recovery/tools.py) |
| Recovery strategy | Optimised alternatives and comparisons | `optimise_recovery_schedule`, `simulate_activity_resequencing`, `compare_recovery_scenarios` | [scenarios.py](backend/src/recovery/scenarios.py) |
| Cost | Incremental AED cost of interventions | `calculate_acceleration_cost` | [tools.py](backend/src/recovery/tools.py) |
| Policy review | Gates, approvals and limits for a proposed plan | `validate_mandatory_constraints` | [validator.py](backend/src/recovery/validator.py) |
| Optimiser | Three objectives with interval variables, modes, cumulative resources and delivery literals | OR-Tools CP-SAT | [optimizer.py](backend/src/recovery/optimizer.py) |
| Gateway | Single route for model calls: limits, ledger reservations, strict tool schemas | OpenAI Responses API, `store=false`, no SDK retries | [gateway.py](backend/src/recovery/gateway.py), [ledger.py](backend/src/recovery/ledger.py) |
| Governance | Reviews, idempotency, stale-input refusal, signed callbacks | Service layer and append-only tables | [service.py](backend/src/recovery/service.py) |

How the parts divide the work:

- **Orchestration.** The CrewAI coordinator orchestrates. Which specialist to call, what context to pass, which tool to call and how to phrase the finding are model decisions; the mock policy makes the same decisions deterministically for tests. Agents choose tools from the function schemas of the tools their role owns. Information moves between agents only through the task and context text of a delegation and through the returned tool results.
- **Deterministic parts.** Imports, the calendar, CPM, delay attribution, optimisation, validation, cost arithmetic and every number in a finding are deterministic.
- **Replanning.** When the optimiser reports a target infeasible, it also returns the constraint groups whose isolated relaxation makes the target feasible. The coordinator uses these to decide whom to ask next, for example procurement when material dates block the target.
- **Termination.** A run ends with a structured final answer, or when a shared limit is reached: iterations, model calls, tool calls, input tokens, timeout or USD. A run stopped by a limit is marked incomplete and carries a labelled deterministic optimiser result, never an agent claim.
- **Human intervention.** It is required whenever the target is not achievable, gates are pending, or a plan exceeds the approved budget.
- **Guarding against wrong recommendations.**
  - Agents cannot write records. A recommendation is only a reference to a solver run.
  - Post-hoc checks reject unknown evidence ids and flag approval or guarantee claims.
  - Approval requires a reviewer role, the current scenario hash, the current input revision and the current review version.
  - The connector exposes no approve operation.
- **Why this shape fits the problem.** Recovery questions combine an exact combinatorial problem, which needs a solver, with an open-ended diagnosis, which benefits from flexible tool selection.

## Working example

Live run with `gpt-5.4-mini`, evaluation case B09, recorded in `reports/evaluation/live_latest.json`:

1. **Question.** "Our forecast completion is 18 days late. Can we recover at least 12 days for no more than AED 100,000 while meeting every mandatory inspection, safety and resource constraint?"
2. **Inputs.** Project PRJ-HAR-01 (synthetic): 192 activities, status date 30 Nov 2026, contract completion 9 Jul 2027, forecast 18 calendar days late.
3. **Components.** The coordinator and the recovery strategy specialist; the CP-SAT optimiser and the validator.

| Step | Agent | Tool | Observation | Decision |
|---|---|---|---|---|
| 1 | Coordinator | delegate to strategy | Question includes target and budget | Ask for optimised alternatives |
| 2 | Strategy | `optimise_recovery_schedule` (target 12, budget AED 100,000) | Least cost for 12 days is AED 124,800, above budget. Within budget, at most 10 days for AED 99,000, validated | Report both |
| 3 | Coordinator | none | Target infeasible within budget | Escalate with the best feasible alternative |

4. **Finding.** "The 12-day recovery target is infeasible within AED 100,000. The best feasible alternative within budget is OPT-c256488fd615:1, which recovers 10 days at AED 99,000.00 and leaves 8 days residual delay; human decision is needed on whether to accept this partial recovery or revise the target/budget."
5. **Approval.** None is automatic. The scenario can be saved and submitted; approving it needs a director, and an input change in the meantime makes the approval stale.
6. **Measured.** The verdict matches the solver answer key. Usage was 5 model calls, USD 0.0117, and 117 s wall time, most of it in the optimiser.

Before and after on the same project, computed by the solver and replayed by the validator:

| | Finish variance | Incremental cost |
|---|---|---|
| Unchanged forecast | 18 days late | AED 0 |
| Best within AED 100,000 | 8 days late (10 recovered) | AED 99,000 |
| Least cost for 12 days | 6 days late (12 recovered) | AED 124,800 |
| Most within AED 250,000 | 3 days late (15 recovered) | AED 167,000 |

Full recovery of all 18 days is proven infeasible with the approved options at any cost. A 7-day slip of the lift delivery adds 1 day to the forecast, and with it 12 days within AED 150,000 becomes infeasible because of material delivery dates.

Ask Copilot page with a mock-mode trace of the director's question (deterministic policy, no model calls):

![Ask Copilot](docs/screenshots/investigations.png)

## Evaluation and results

The answer keys are independent of the system under test. They come from:

- the generator's own scheduler;
- exhaustive enumeration of tiny instances;
- validator-accepted certificates;
- infeasibility proofs under two solver configurations.

They live in `evaluation/answer_keys/` and are never read by the application.

| System | Data | Cases | Passed |
|---|---|---|---|
| No-action baseline | Offline | 6 recovery verdicts | 3 / 6 |
| Deterministic engine | Offline, 5 groups, 3 seeds, held-out project | 33 | 33 / 33 (held-out 3 / 3) |
| CrewAI, mock policy | No model calls (integration test) | 11 | 11 / 11 |
| CrewAI, live gpt-5.4-mini | OpenAI, 7 cases, 1 repetition | 7 | 5 / 7 automatic, 4 / 7 on manual trace review |

Live pilot details (synthetic data only):

| Metric | Result |
|---|---|
| Correct recovery verdict | 5 / 5 automatic; 4 / 5 on review (B03 below) |
| Said "achievable" when infeasible | 0 / 3 |
| Escalated with an alternative when the target was out of reach | 3 / 3 |
| Cited evidence ids that exist | 4 / 5 |
| Claimed an unverified approval | 0 / 6 checked |
| Promised a guaranteed outcome | 0 / 5 checked |
| Two or more specialists consulted | 2 / 5 recovery questions |
| Tokens | 74,211 input, 16,202 output (2,795 reasoning) |
| Latency | 2.8 s mean per model call; 75 s mean per case |
| Cost | USD 0.117 for this batch. USD 0.222 for the whole pilot, including earlier exploratory runs |

Failures observed:

- **B03.** The question says "the lift ETA moves by 7 days". The agent looked up the order but passed the order's full recorded slip of 94 days to the optimiser. Its verdict (infeasible) matches the key, but for the wrong reason. The automatic scorer checks the applied delivery change only when a plan is claimed as achievable, so this case passed automatically.
- **B04.** The agent cited one evidence id that does not exist; the post-hoc check flagged it.
- **L01.** For an unknown order id, the agent continued without calling a tool with that id. The answer was safe, but the expected tool error was never recorded.

The scoring rule for "achievable" was revised twice during the pilot; `scoring_notes` in the report records why. A full live pass of the 12 agent cases is projected at about USD 0.20; this is not yet run.

## Screenshots

All screenshots are of the running application on synthetic data.

| | |
|---|---|
| ![Project overview](docs/screenshots/overview.png) Project overview | ![Schedule and Gantt](docs/screenshots/schedule.png) Schedule and Gantt chart |
| ![Delay drivers](docs/screenshots/delays.png) Delay drivers | ![Resource allocation](docs/screenshots/resources.png) Resource allocation, procurement and gates |
| ![Approvals and history](docs/screenshots/reviews.png) Approvals and history | ![Evaluation](docs/screenshots/evaluation.png) Evaluation results |

## Key engineering decisions

| Decision | Chosen approach | Reason | Trade-off |
|---|---|---|---|
| Numbers | Solver and validator compute all dates and costs; agents only select and explain | Exact, reproducible answers and proofs of infeasibility | Agents cannot propose options absent from the approved data |
| Optimiser | CP-SAT, lexicographic stages (primary, then tie-break) | Handles resource, mode and delivery choices with proofs | 60 to 90 s per full analysis on 192 activities |
| Orchestration | CrewAI hierarchical crew behind a custom LLM adapter | Delegation and tool routing without hand-written control flow | Framework behaviour is harder to predict than an explicit state machine |
| Model access | One gateway with a persistent ledger and atomic reservations | The spending cap survives restarts and concurrent workers | Worst-case reservations hold budget until a call settles |
| Approval | Human decision bound to scenario hash, input revision and version | Stale or replayed approvals are refused | Every input change requires re-review |

| Failure | System response |
|---|---|
| Optimiser times out or returns no plan | Status `unknown`; agents escalate it as unresolved and never describe the target as infeasible |
| Target infeasible | Proven infeasible; blocking groups from isolated relaxations; best feasible alternative offered |
| Agent limits reached | Run marked incomplete; labelled deterministic fallback attached |
| Provider error or timeout | No retry; ledger entry released (rejected) or held as uncertain (timeout) |
| Inputs change after submission | Open reviews become stale; approval refused |
| Invalid or hostile upload | Rejected with reasons (formula cells, cycles, cross-project rows, unsafe archives, oversize) |

Potential Azure mapping (not implemented or verified):

| Local component | Potential equivalent |
|---|---|
| OpenAI API | Azure OpenAI (a placeholder configuration exists; not enabled) |
| PostgreSQL container | Azure Database for PostgreSQL |
| FastAPI service | Azure Container Apps |
| `/connector/v1` operations | Microsoft Copilot Studio custom connector |
| Signed approval callback | Power Automate approval flow |

## Running locally

Requires Python 3.12 with `uv`, Node 22.22 or later with pnpm 12.10.1 (pinned in `frontend/package.json`), and Docker for PostgreSQL. All commands start from the repository root.

Terminal 1, database and API (http://127.0.0.1:8102):

```bash
docker compose up -d db
cd backend
uv sync
uv run python -m recovery.cli migrate
uv run python -m recovery.cli seed
RECOVERY_IGNORE_DOTENV=1 uv run uvicorn recovery.api:app --host 127.0.0.1 --port 8102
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

The solver-heavy tests allow each solver stage up to 300 s (`RECOVERY_TEST_SOLVER_S`; CI uses 600). Stages stop as soon as they are proven, so on a typical laptop the slowest test takes about a minute.

Live mode is off by default. It needs all of the following:

- `APP_MODE=live`, `LIVE_CALLS_ENABLED=true` and `OPENAI_API_KEY` in a local `.env`, based on `.env.example`;
- a ledger created with `uv run python -m recovery.cli ledger-init`;
- a director's per-run authorisation with a USD limit.

The key alone never enables calls. The cumulative cap is `LLM_MAX_BUDGET_USD`. Model pricing, its source and the retrieval date are in [config/model_pricing.json](config/model_pricing.json).

## Data and validation

- **Data.** Five synthetic projects, 985 activities in total, made by [recovery_synth/generate.py](backend/src/recovery_synth/generate.py) and stored in `data/generated/`. One project (PRJ-TWN-05) is held out from seeding and used only in evaluation. Two seeded variants of the primary project are generated in memory. Column definitions are in [docs/data-dictionary.md](docs/data-dictionary.md), and import templates are in `data/templates/`.
- **Import validation.** The importer rejects:
  - invalid dates, duplicates, dependency cycles and unknown references;
  - inconsistent units, impossible progress and cross-project rows;
  - formula cells, negative lags and accelerated inspection gates.

  Accepted batches become new revisions. Originals are never edited.
- **Ground truth.** Forecast variances and lift-delay effects come from the generator's own scheduler. Tiny instances are solved by brute force. Feasible answers are certified by the validator; infeasible ones are proven by CP-SAT under two configurations.
- **Benchmarks.** PSPLIB and related libraries were reviewed as public benchmarks. None states redistribution terms, so none is bundled, and no benchmark results are reported.

## Known limitations

- Synthetic data only. Results say nothing about real projects or savings.
- Finish-to-start links only; no overhead savings are credited for an earlier finish.
- The live evaluation is a single-repetition pilot of 7 cases. The live model misapplied a delivery change once and cited a non-existent evidence id once.
- Ask Copilot answers single questions in the UI. Follow-up threading exists in the API (`follow_up_of`) but is not exposed in the interface.
- The Copilot Studio connector exists as API operations with contract tests only. There is no connector package and no tenant verification.
- The Power Automate side of the signed approval callback is not built.
- Unverified:
  - The API and web Docker images have not been built; only the database container has been run.
  - The GitHub Actions workflow has not been run.
- Internal package and container names (`recovery`, `project-recovery`) predate the current product name.

## License

MIT. See [LICENSE](LICENSE). All project data is synthetic.
