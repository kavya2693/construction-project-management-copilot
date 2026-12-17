import { render, screen } from "@testing-library/react";
import type { ScheduleActivity } from "../types";
import { buildScale, Gantt, PX_PER_DAY } from "./Gantt";

const act = (id: string, start: string, finish: string, extra: Partial<ScheduleActivity> = {}): ScheduleActivity => ({
  id,
  wbs: "1.1",
  name: `Activity ${id}`,
  kind: "task",
  trade: "civil",
  zone: "",
  state: "not_started",
  baseline_start: start,
  baseline_finish: finish,
  start,
  finish,
  float_wd: 3,
  critical: false,
  gate_status: null,
  ...extra,
});

describe("buildScale", () => {
  it("pads the range and maps dates linearly", () => {
    const s = buildScale([act("A", "2027-01-10", "2027-01-20")], ["2027-01-05"], "week");
    expect(s.start).toBe("2026-12-29");
    expect(s.x("2026-12-29")).toBe(0);
    expect(s.x("2027-01-05")).toBe(7 * PX_PER_DAY.week);
    expect(s.end).toBe("2027-02-03");
  });

  it("includes scenario dates in the range", () => {
    const s = buildScale([act("A", "2027-01-10", "2027-01-20", { scenario_start: "2027-03-01", scenario_finish: "2027-03-02" })], [], "month");
    expect(s.end >= "2027-03-02").toBe(true);
  });
});

describe("Gantt", () => {
  const acts = [
    act("A", "2027-01-04", "2027-01-08", { critical: true }),
    act("B", "2027-01-11", "2027-01-15"),
    act("M", "2027-01-18", "2027-01-18", { kind: "milestone", critical: true }),
  ];

  it("renders one bar group per activity and dependency arrows between visible rows", () => {
    const { container } = render(
      <Gantt
        activities={acts}
        dependencies={[
          { from: "A", to: "B", lag: 0 },
          { from: "B", to: "M", lag: 0 },
          { from: "B", to: "HIDDEN", lag: 0 },
        ]}
        statusDate="2027-01-04"
        contractDate="2027-01-20"
        zoom="week"
        showBaseline
        showScenario={false}
        showLinks
      />,
    );
    expect(screen.getByTestId("bar-A")).toBeInTheDocument();
    expect(screen.getByTestId("bar-M").querySelector("path.milestone.critical")).not.toBeNull();
    expect(container.querySelectorAll("path.link")).toHaveLength(2);
    expect(container.querySelectorAll("rect.bar.critical")).toHaveLength(1);
    expect(container.querySelectorAll("rect.bar.baseline")).toHaveLength(2);
  });

  it("draws scenario bars only when asked", () => {
    const withScenario = [act("A", "2027-01-04", "2027-01-08", { scenario_start: "2027-01-04", scenario_finish: "2027-01-06", scenario_mode: "M-A-OT" })];
    const { container, rerender } = render(
      <Gantt activities={withScenario} dependencies={[]} statusDate="2027-01-04" contractDate="2027-01-20" zoom="week" showBaseline={false} showScenario={false} showLinks={false} />,
    );
    expect(container.querySelectorAll("rect.bar.scenario")).toHaveLength(0);
    rerender(<Gantt activities={withScenario} dependencies={[]} statusDate="2027-01-04" contractDate="2027-01-20" zoom="week" showBaseline={false} showScenario showLinks={false} />);
    expect(container.querySelectorAll("rect.bar.scenario.accelerated")).toHaveLength(1);
  });
});
