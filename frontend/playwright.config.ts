import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "./e2e",
  timeout: 240_000,
  expect: { timeout: 30_000 },
  use: { baseURL: process.env.E2E_BASE_URL ?? "http://127.0.0.1:3102", viewport: { width: 1440, height: 900 } },
  reporter: [["list"]],
});
