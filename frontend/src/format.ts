const DAY_MS = 86_400_000;

export function parseDate(iso: string): number {
  const [y, m, d] = iso.split("-").map(Number);
  return Date.UTC(y ?? 1970, (m ?? 1) - 1, d ?? 1);
}

export function daysBetween(a: string, b: string): number {
  return Math.round((parseDate(b) - parseDate(a)) / DAY_MS);
}

export function addDays(iso: string, n: number): string {
  return new Date(parseDate(iso) + n * DAY_MS).toISOString().slice(0, 10);
}

export function fmtDate(iso: string | null | undefined): string {
  if (!iso) return "-";
  const d = new Date(parseDate(iso));
  return d.toLocaleDateString("en-GB", { day: "2-digit", month: "short", year: "numeric", timeZone: "UTC" });
}

export function fmtAed(v: string | number | null | undefined): string {
  if (v === null || v === undefined || v === "") return "-";
  const n = typeof v === "string" ? Number(v) : v;
  if (!Number.isFinite(n)) return "-";
  return `AED ${n.toLocaleString("en-US", { minimumFractionDigits: 0, maximumFractionDigits: 2 })}`;
}

export function plural(n: number, word: string): string {
  return `${n} ${word}${Math.abs(n) === 1 ? "" : "s"}`;
}

export function statusTone(status: string): "good" | "warn" | "bad" | "neutral" {
  if (["optimal", "feasible", "approved", "complete", "passed", "ok"].includes(status)) return "good";
  if (["infeasible", "rejected", "failed", "stale", "invalid"].includes(status)) return "bad";
  if (["unknown", "paused", "escalated", "incomplete", "submitted", "running", "queued", "pending", "interrupted"].includes(status)) return "warn";
  return "neutral";
}
