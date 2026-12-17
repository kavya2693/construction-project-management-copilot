import { addDays, daysBetween, fmtAed, statusTone } from "./format";

describe("format", () => {
  it("counts calendar days across month ends without timezone drift", () => {
    expect(daysBetween("2027-02-27", "2027-03-01")).toBe(2);
    expect(addDays("2027-07-27", -12)).toBe("2027-07-15");
  });
  it("formats AED with grouping", () => {
    expect(fmtAed("124800.00")).toBe("AED 124,800");
    expect(fmtAed(null)).toBe("-");
  });
  it("maps statuses to tones", () => {
    expect(statusTone("infeasible")).toBe("bad");
    expect(statusTone("unknown")).toBe("warn");
    expect(statusTone("optimal")).toBe("good");
  });
});
