import { AlertOctagon, AlertTriangle, CheckCircle2, CircleHelp, CircleSlash, CornerUpLeft, Loader2 } from "lucide-react";
import { ReactNode } from "react";

const DECISION_ICON: Record<string, any> = {
  APPROVE: CheckCircle2, PASS: CheckCircle2, RETURN: CornerUpLeft, REJECT: AlertOctagon, FAIL: AlertOctagon,
  REFER: CircleHelp, UNCERTAIN: AlertTriangle, NOT_APPLICABLE: CircleSlash,
};

/** Status / decision badge: colour is never the only cue - icon + label always present. */
export function Badge({ value, label }: { value?: string | null; label?: string }) {
  if (!value) return <span className="badge">-</span>;
  const Icon = DECISION_ICON[value];
  return (
    <span className={`badge b-${value}`}>
      {Icon ? <Icon size={13} aria-hidden /> : null}
      {label ?? value.replace(/_/g, " ")}
    </span>
  );
}

export function Stat({ label, value, hint }: { label: string; value: ReactNode; hint?: ReactNode }) {
  return (
    <div className="card stat">
      <div className="label">{label}</div>
      <div className="value">{value}</div>
      {hint ? <div className="hint">{hint}</div> : null}
    </div>
  );
}

export function Loading({ what = "Loading" }: { what?: string }) {
  return (
    <div className="empty row" style={{ justifyContent: "center" }}>
      <Loader2 size={16} className="spin" /> {what}...
    </div>
  );
}

export function ErrorBox({ error }: { error?: string | null }) {
  return error ? <div className="err">{error}</div> : null;
}

export function Hero({ kicker, title, children, actions }: { kicker: string; title: string; children?: ReactNode; actions?: ReactNode }) {
  return (
    <section className="hero">
      <div className="hero-row">
        <div style={{ minWidth: 0 }}>
          <small>{kicker}</small>
          <h1>{title}</h1>
        </div>
        {actions ? <div className="hero-actions">{actions}</div> : null}
      </div>
      {children ? <div style={{ marginTop: 8, opacity: 0.9, position: "relative", zIndex: 1 }}>{children}</div> : null}
    </section>
  );
}

export function pct(v?: number | null, digits = 1): string {
  return v === null || v === undefined || Number.isNaN(v) ? "-" : `${(v * 100).toFixed(digits)}%`;
}

export function num(v?: number | null, digits = 0): string {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "-";
  return Number(v).toLocaleString(undefined, { maximumFractionDigits: digits, minimumFractionDigits: digits });
}

export function ms(v?: number | null): string {
  if (v === null || v === undefined) return "-";
  return v >= 1000 ? `${(v / 1000).toFixed(2)} s` : `${Math.round(v)} ms`;
}

export function when(s?: string | null): string {
  if (!s) return "-";
  const d = new Date(s);
  return d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

export function Conf({ v }: { v?: number | null }) {
  if (v === null || v === undefined) return <span className="muted">-</span>;
  const cls = v >= 0.85 ? "b-PASS" : v >= 0.6 ? "b-UNCERTAIN" : "b-FAIL";
  return <span className={`badge ${cls} tnum`}>{(v * 100).toFixed(0)}%</span>;
}

export function Json({ value }: { value: any }) {
  return <pre className="json">{JSON.stringify(value, null, 2)}</pre>;
}

export function Tabs({ tabs, value, onChange }: { tabs: { id: string; label: string }[]; value: string; onChange: (id: string) => void }) {
  return (
    <div className="tabs" role="tablist">
      {tabs.map((t) => (
        <button key={t.id} role="tab" aria-selected={value === t.id} className={`tab ${value === t.id ? "active" : ""}`} onClick={() => onChange(t.id)}>
          {t.label}
        </button>
      ))}
    </div>
  );
}

export function Drawer({ open, onClose, children }: { open: boolean; onClose: () => void; children: ReactNode }) {
  if (!open) return null;
  return (
    <>
      <div className="overlay" onClick={onClose} />
      <aside className="drawer" role="dialog">
        <div className="row between" style={{ marginBottom: 12 }}>
          <span />
          <button className="btn ghost small" onClick={onClose}>Close</button>
        </div>
        {children}
      </aside>
    </>
  );
}
