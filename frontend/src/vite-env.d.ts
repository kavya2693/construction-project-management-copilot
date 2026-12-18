/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_DIRECTOR_TOKEN?: string;
  readonly VITE_PLANNER_TOKEN?: string;
  readonly VITE_VIEWER_TOKEN?: string;
  readonly VITE_ALLOW_DEMO_TOKENS?: string;
}
