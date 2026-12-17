import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { api, DEMO_TOKENS, setToken, type Role } from "./api";
import { DelaysPage } from "./pages/Delays";
import { EvaluationPage } from "./pages/Evaluation";
import { InvestigationsPage } from "./pages/Investigations";
import { OverviewPage } from "./pages/Overview";
import { ResourcesPage } from "./pages/Resources";
import { ReviewsPage } from "./pages/Reviews";
import { SchedulePage } from "./pages/Schedule";
import { SimulatorPage } from "./pages/Simulator";

export const PAGES = [
  { id: "overview", label: "Project overview" },
  { id: "schedule", label: "Schedule & Gantt" },
  { id: "delays", label: "Delay drivers" },
  { id: "resources", label: "Resource allocation" },
  { id: "simulator", label: "Schedule optimisation" },
  { id: "investigations", label: "Ask Copilot" },
  { id: "reviews", label: "Approvals & history" },
  { id: "evaluation", label: "Evaluation" },
] as const;
export type PageId = (typeof PAGES)[number]["id"];

interface Project {
  project_id: string;
  name: string;
  revision: number;
}

interface Settings {
  app_mode: string;
  model: string;
  live_ready: boolean;
  live_blockers: string[];
  budget_usd: string;
  ledger?: { status?: string; committed_usd?: string; remaining_usd?: string };
}

interface Ctx {
  projectId: string;
  role: Role;
  revisionTick: number;
  bump: () => void;
  go: (page: PageId, params?: Record<string, string>) => void;
  params: Record<string, string>;
  settings: Settings | null;
}

const AppCtx = createContext<Ctx | null>(null);

export function useApp(): Ctx {
  const c = useContext(AppCtx);
  if (!c) throw new Error("app context missing");
  return c;
}

function readHash(): { page: PageId; params: Record<string, string> } {
  const [p, q] = window.location.hash.replace(/^#\/?/, "").split("?");
  const page = (PAGES.find((x) => x.id === p)?.id ?? "overview") as PageId;
  return { page, params: Object.fromEntries(new URLSearchParams(q ?? "")) };
}

export default function App() {
  const [{ page, params }, setRoute] = useState(readHash);
  const [role, setRole] = useState<Role>(() => (sessionStorage.getItem("role") as Role) || "director");
  const [projects, setProjects] = useState<Project[]>([]);
  const [projectId, setProjectId] = useState<string>(() => sessionStorage.getItem("project") || "PRJ-HAR-01");
  const [settings, setSettings] = useState<Settings | null>(null);
  const [tick, setTick] = useState(0);
  const [error, setError] = useState<string | null>(null);

  setToken(DEMO_TOKENS[role]);

  useEffect(() => {
    const onHash = () => setRoute(readHash());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  useEffect(() => {
    sessionStorage.setItem("role", role);
    api
      .get<Project[]>("/api/projects")
      .then((ps) => {
        setProjects(ps);
        setError(null);
      })
      .catch((e: Error) => setError(e.message));
    api
      .get<Settings>("/api/settings")
      .then(setSettings)
      .catch(() => setSettings(null));
  }, [role, tick]);

  useEffect(() => {
    sessionStorage.setItem("project", projectId);
  }, [projectId]);

  const go = useCallback((p: PageId, prm?: Record<string, string>) => {
    const q = prm ? `?${new URLSearchParams(prm).toString()}` : "";
    window.location.hash = `/${p}${q}`;
  }, []);
  const bump = useCallback(() => setTick((t) => t + 1), []);
  const ctx = useMemo<Ctx>(() => ({ projectId, role, revisionTick: tick, bump, go, params, settings }), [projectId, role, tick, bump, go, params, settings]);
  const current = projects.find((p) => p.project_id === projectId);

  return (
    <AppCtx.Provider value={ctx}>
      <div className="shell">
        <aside className="nav">
          <div className="brand">
            <div className="brand-mark">PM</div>
            <div>
              <div className="brand-name">Project Management Copilot</div>
              <div className="brand-sub">Construction project intelligence</div>
            </div>
          </div>
          <nav aria-label="Pages">
            {PAGES.map((p, i) => (
              <a key={p.id} href={`#/${p.id}`} className={page === p.id ? "active" : ""} aria-current={page === p.id ? "page" : undefined}>
                <span className="nav-num">{i + 1}</span>
                {p.label}
              </a>
            ))}
          </nav>
          <div className="nav-foot">
            <div className={`mode-pill ${settings?.app_mode ?? "offline"}`}>Mode: {settings?.app_mode ?? "…"}</div>
            <div className="muted small">Fictional data. Planning analysis only; no site instructions.</div>
          </div>
        </aside>
        <main>
          <header className="topbar">
            <label>
              Project
              <select value={projectId} onChange={(e) => setProjectId(e.target.value)} aria-label="Project">
                {projects.map((p) => (
                  <option key={p.project_id} value={p.project_id}>
                    {p.project_id} · {p.name}
                  </option>
                ))}
              </select>
            </label>
            {current && <span className="muted">input revision {current.revision}</span>}
            <span className="spacer" />
            <label>
              Signed in as (demo)
              <select value={role} onChange={(e) => setRole(e.target.value as Role)} aria-label="Role">
                <option value="director">Project director</option>
                <option value="planner">Planner</option>
                <option value="viewer">Viewer</option>
              </select>
            </label>
          </header>
          {error && <div className="note bad">{error}</div>}
          <div className="page" key={`${projectId}-${role}`}>
            {page === "overview" && <OverviewPage />}
            {page === "schedule" && <SchedulePage />}
            {page === "delays" && <DelaysPage />}
            {page === "resources" && <ResourcesPage />}
            {page === "simulator" && <SimulatorPage />}
            {page === "investigations" && <InvestigationsPage />}
            {page === "reviews" && <ReviewsPage />}
            {page === "evaluation" && <EvaluationPage />}
          </div>
        </main>
      </div>
    </AppCtx.Provider>
  );
}
