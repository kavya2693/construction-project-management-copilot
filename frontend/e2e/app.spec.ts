import { expect, test, type Page } from "@playwright/test";

// Runs against a seeded stack (docker compose up, or the local API and dev server). Mock mode only: no model calls.

const PAGES: [string, RegExp][] = [
  ["overview", /^Harbour Crest Residences/],
  ["schedule", /^Schedule$/],
  ["delays", /^Delay drivers$/],
  ["resources", /^Resource allocation/],
  ["simulator", /^Schedule optimisation$/],
  ["investigations", /^Ask Copilot$/],
  ["reviews", /^Approvals, revisions and history$/],
  ["evaluation", /^Evaluation$/],
];

function collectErrors(page: Page): string[] {
  const errors: string[] = [];
  page.on("console", (m) => m.type() === "error" && errors.push(m.text()));
  page.on("pageerror", (e) => errors.push(String(e)));
  return errors;
}

async function asRole(page: Page, role: "director" | "planner" | "viewer") {
  await page.goto("/#/overview");
  await page.getByLabel("Role").selectOption(role);
}

test("every page renders its heading without console errors", async ({ page }) => {
  const errors = collectErrors(page);
  for (const [id, heading] of PAGES) {
    await page.goto(`/#/${id}`);
    await expect(page.locator("h1").first()).toHaveText(heading);
  }
  expect(errors).toEqual([]);
});

test("a viewer cannot start a simulation or an investigation", async ({ page }) => {
  await asRole(page, "viewer");
  await page.goto("/#/simulator");
  await expect(page.getByRole("button", { name: "Run analysis" })).toBeDisabled();
  await expect(page.getByText("Viewers cannot start simulations.")).toBeVisible();
  await page.goto("/#/investigations");
  await expect(page.getByRole("button", { name: "Start investigation" })).toBeDisabled();
});

test("the optimiser answers a 12-day target on an AED 100,000 budget", async ({ page }) => {
  await asRole(page, "director");
  await page.goto("/#/simulator");
  await page.getByLabel("Target recovery days").fill("12");
  await page.getByLabel("Budget AED").fill("100000");
  await page.getByRole("button", { name: "Run analysis" }).click();

  const answer = page.locator(".answer");
  await expect(answer).toBeVisible({ timeout: 230_000 });
  await expect(answer).toContainText("Not achievable within budget");
  await expect(answer).toContainText("proven infeasible by the solver");
  await expect(page.getByRole("cell", { name: /Maximum recovery within budget/ })).toBeVisible();
});

test("a mock investigation completes with a labelled trace and automatic checks", async ({ page }) => {
  await asRole(page, "planner");
  await page.goto("/#/investigations");
  await expect(page.getByRole("radio", { name: /Mock agents/ })).toBeChecked();
  await page.getByRole("button", { name: "Start investigation" }).click();

  await expect(page.getByText("mock trace")).toBeVisible({ timeout: 30_000 });
  await expect(page.getByRole("heading", { name: "Automatic checks" })).toBeVisible({ timeout: 230_000 });
  await expect(page.getByText("no cost (mock)")).toBeVisible();
});
