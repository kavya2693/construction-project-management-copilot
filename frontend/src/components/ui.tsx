import type { ReactNode } from "react";
import { statusTone } from "../format";

export function Badge({ status, children }: { status: string; children?: ReactNode }) {
  return <span className={`badge ${statusTone(status)}`}>{children ?? status}</span>;
}

export function Kpi({ label, value, sub, tone }: { label: string; value: ReactNode; sub?: ReactNode; tone?: "good" | "warn" | "bad" }) {
  return (
    <div className={`kpi ${tone ?? ""}`}>
      <div className="kpi-label">{label}</div>
      <div className="kpi-value">{value}</div>
      {sub && <div className="kpi-sub">{sub}</div>}
    </div>
  );
}

export function Card({ title, actions, children, className }: { title?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={`card ${className ?? ""}`}>
      {(title || actions) && (
        <header className="card-head">
          {title && <h2>{title}</h2>}
          {actions && <div className="card-actions">{actions}</div>}
        </header>
      )}
      {children}
    </section>
  );
}

export function ErrorNote({ error }: { error: unknown }) {
  if (!error) return null;
  const msg = error instanceof Error ? error.message : String(error);
  return (
    <div className="note bad" role="alert">
      {msg}
    </div>
  );
}

export function Loading({ label = "Loading" }: { label?: string }) {
  return <div className="loading">{label}…</div>;
}

export function EvidenceChips({ ids, index }: { ids: string[]; index?: Record<string, string> }) {
  if (!ids.length) return <span className="muted">none</span>;
  return (
    <span className="chips">
      {ids.map((id) => (
        <span key={id} className="chip" title={index?.[id] ?? id}>
          {id}
        </span>
      ))}
    </span>
  );
}
