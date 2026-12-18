export type Role = "director" | "planner" | "viewer";

// Tokens for the demo role switcher come from VITE_*_TOKEN at build time. The local-dev values match the
// backend's COPILOT_ALLOW_DEMO_TOKENS fallback and are used only by the dev server or when VITE_ALLOW_DEMO_TOKENS=true.
const env = import.meta.env;
const allowDemo = env.DEV || env.VITE_ALLOW_DEMO_TOKENS === "true";
const configured = (value: string | undefined, role: Role): string => value || (allowDemo ? `local-dev-${role}-token` : "");

export const DEMO_TOKENS: Record<Role, string> = {
  director: configured(env.VITE_DIRECTOR_TOKEN, "director"),
  planner: configured(env.VITE_PLANNER_TOKEN, "planner"),
  viewer: configured(env.VITE_VIEWER_TOKEN, "viewer"),
};

export class ApiError extends Error {
  status: number;
  detail: unknown;
  constructor(status: number, message: string, detail?: unknown) {
    super(message);
    this.status = status;
    this.detail = detail;
  }
}

let token = DEMO_TOKENS.director;

export function setToken(t: string): void {
  token = t;
}

async function request<T>(method: string, path: string, body?: unknown, headers: Record<string, string> = {}): Promise<T> {
  const init: RequestInit = { method, headers: { Authorization: `Bearer ${token}`, ...headers } };
  if (body instanceof FormData) {
    init.body = body;
  } else if (body !== undefined) {
    init.body = JSON.stringify(body);
    (init.headers as Record<string, string>)["Content-Type"] = "application/json";
  }
  const res = await fetch(path, init);
  if (!res.ok) {
    let message = `${res.status} ${res.statusText}`;
    let detail: unknown;
    try {
      const j = await res.json();
      message = j.error ?? (typeof j.detail === "string" ? j.detail : message);
      detail = j.detail;
    } catch {
      /* non-JSON error body */
    }
    throw new ApiError(res.status, message, detail);
  }
  return (await res.json()) as T;
}

export const api = {
  get: <T,>(path: string) => request<T>("GET", path),
  post: <T,>(path: string, body?: unknown, headers?: Record<string, string>) => request<T>("POST", path, body, headers),
  download: async (path: string, filename: string) => {
    const res = await fetch(path, { headers: { Authorization: `Bearer ${token}` } });
    if (!res.ok) throw new ApiError(res.status, "export failed");
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    a.click();
    URL.revokeObjectURL(url);
  },
};

export function newIdempotencyKey(): string {
  return typeof crypto !== "undefined" && "randomUUID" in crypto ? crypto.randomUUID() : `k-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}
