import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [react()],
  // VITE_* values (demo role tokens) are read from the repository-root .env, shared with the backend
  envDir: "..",
  server: {
    proxy: {
      "/api": "http://127.0.0.1:8102",
      "/connector": "http://127.0.0.1:8102",
    },
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test/setup.ts"],
    include: ["src/**/*.test.{ts,tsx}"],
  },
});
