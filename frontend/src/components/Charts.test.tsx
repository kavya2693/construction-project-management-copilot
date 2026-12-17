import { render } from "@testing-library/react";
import { CostRecoveryChart, Heatmap } from "./Charts";

describe("CostRecoveryChart", () => {
  it("separates approved, unapproved and single-lever points", () => {
    const { container } = render(
      <CostRecoveryChart
        budget={250000}
        target={12}
        points={[
          { label: "min cost", days: 12, cost: 124800, kind: "alternative", approved: true },
          { label: "uncapped", days: 15, cost: 300000, kind: "alternative", approved: false },
          { label: "modes only", days: 6, cost: 29400, kind: "lever", approved: true },
        ]}
      />,
    );
    expect(container.querySelectorAll("circle.pt.approved")).toHaveLength(1);
    expect(container.querySelectorAll("circle.pt.unapproved")).toHaveLength(1);
    expect(container.querySelectorAll("rect.pt.lever")).toHaveLength(1);
    expect(container.querySelector(".budget-line")).not.toBeNull();
  });
});

describe("Heatmap", () => {
  it("colours cells by utilisation band and flags breaches", () => {
    const { getByTestId } = render(
      <Heatmap weeks={["2027-01-04", "2027-01-11"]} rows={[{ id: "CR-1", label: "Crew", values: { "2027-01-04": 0.6, "2027-01-11": 1.4 } }]} />,
    );
    expect(getByTestId("hm-CR-1-2027-01-04")).toHaveClass("u2");
    expect(getByTestId("hm-CR-1-2027-01-11")).toHaveClass("u4");
  });
});
