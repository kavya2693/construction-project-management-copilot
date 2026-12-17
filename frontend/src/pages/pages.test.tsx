import { filterActivities } from "./Schedule";
import { pointsFor } from "./Simulator";
import { describeEvent } from "./Investigations";
import type { Run, ScheduleView } from "../types";

const view = {
  activities: [
    { id: "A", wbs: "2.1", name: "Slab", trade: "civil", zone: "Z1", critical: true },
    { id: "B", wbs: "11.1", name: "Lift install", trade: "lift", zone: "", critical: false },
  ],
} as unknown as ScheduleView;

describe("schedule filters", () => {
  it("filters by critical flag, work package and search text", () => {
    expect(filterActivities(view, { criticalOnly: true, query: "", group: "" }).map((a) => a.id)).toEqual(["A"]);
    expect(filterActivities(view, { criticalOnly: false, query: "lift", group: "" }).map((a) => a.id)).toEqual(["B"]);
    expect(filterActivities(view, { criticalOnly: false, query: "", group: "11" }).map((a) => a.id)).toEqual(["B"]);
  });
});

describe("simulator chart points", () => {
  it("plots feasible alternatives and levers, skipping alternatives without a plan", () => {
    const run = {
      status: "complete",
      result: {
        status: "ok",
        alternatives: [
          { label: "a1", feasible: true, approved: true, recovery_days: 12, cost_aed: "124800.00", status: "optimal" },
          { label: "a2", feasible: false, approved: false, status: "infeasible" },
        ],
        lever_analysis: [{ lever: "modes", label: "modes", status: "optimal", options_available: 3, recovery_days: 6, cost_aed: "29400.00" }],
      },
    } as unknown as Run;
    const pts = pointsFor(run);
    expect(pts).toHaveLength(2);
    expect(pts[1]).toMatchObject({ kind: "lever", days: 6, cost: 29400 });
  });
});

describe("investigation timeline text", () => {
  it("describes delegation without exposing internal tool names", () => {
    const text = describeEvent({ seq: 2, agent: "coordinator", event_type: "model_call", tool: null, trace_kind: "mock", evidence_ids: [], input_tokens: 1, output_tokens: 1, cost_usd: 0, elapsed_ms: 0, detail: { tool_calls: ["delegate_work_to_coworker"] } });
    expect(text).toBe("Decided to call a specialist");
  });
});
