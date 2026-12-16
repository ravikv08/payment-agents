"use client";
import { deltaText, fmtUnit } from "@/lib/format";

const ST_LABEL: Record<string, string> = { ok: "On track", watch: "Watch", breach: "Off target", unknown: "No data" };
const ST_ICON: Record<string, string> = { ok: "✓", watch: "!", breach: "✕", unknown: "·" };

export function Status({ s }: { s: string }) {
  return <span className={`st st-${s}`}><span aria-hidden>{ST_ICON[s] ?? "·"}</span>{ST_LABEL[s] ?? s}</span>;
}

const SEV_ICON: Record<string, string> = { critical: "▲", high: "◆", medium: "●", low: "○" };
export function Sev({ s }: { s: string }) {
  return <span className={`sev sev-${s}`}><span aria-hidden>{SEV_ICON[s]}</span>{s}</span>;
}

export function Card({ title, sub, right, children, className = "" }:
  { title?: React.ReactNode; sub?: React.ReactNode; right?: React.ReactNode; children: React.ReactNode; className?: string }) {
  return (
    <section className={"card " + className}>
      {(title || right) && (
        <div className="card-head">
          <div className="grow"><h2>{title}</h2>{sub && <div className="small faint">{sub}</div>}</div>
          {right}
        </div>
      )}
      {children}
    </section>
  );
}

export function PageHead({ title, sub, right }: { title: string; sub?: React.ReactNode; right?: React.ReactNode }) {
  return (
    <div className="page-head">
      <div className="grow"><h1>{title}</h1>{sub && <p>{sub}</p>}</div>
      {right}
    </div>
  );
}

export function Seg<T extends string>({ value, options, onChange, label }:
  { value: T; options: readonly T[] | [T, string][]; onChange: (v: T) => void; label?: string }) {
  const opts = (options as any[]).map((o) => (Array.isArray(o) ? o : [o, o])) as [T, string][];
  return (
    <div className="seg" role="group" aria-label={label}>
      {opts.map(([v, l]) => <button key={v} className={value === v ? "on" : ""} onClick={() => onChange(v)}>{l}</button>)}
    </div>
  );
}

const LOWER_BETTER = new Set(["fraud_rate_bps", "fraud_loss", "chargeback_rate_bps", "recon_breaks", "p95_latency"]);

export function Kpi({ k, spark }: { k: any; spark?: React.ReactNode }) {
  const d = deltaText(k.value, k.baseline, k.unit);
  const up = k.value != null && k.baseline != null ? k.value - k.baseline : 0;
  const good = LOWER_BETTER.has(k.key) ? up < 0 : up > 0;
  const tgt = k.target ? `${k.target.direction === "min" ? "target ≥" : "limit ≤"} ${fmtUnit(k.target.target_value, k.unit)}` : null;
  return (
    <div className="card kpi">
      <div className="label">{k.label}<span className="grow" style={{ flex: 1 }} /><Status s={k.status} /></div>
      <div className="value">{fmtUnit(k.value, k.unit)}</div>
      <div className="meta">
        {d && <span className={Math.abs(up) < 1e-9 ? "delta-flat" : good ? "delta-good" : "delta-bad"}>{d} vs baseline</span>}
        {tgt && <span title="Demo target, not a real commitment">{tgt}</span>}
      </div>
      {spark}
    </div>
  );
}

export function Loading({ h = 90 }: { h?: number }) {
  return <div className="skeleton" style={{ height: h }} aria-busy="true" />;
}

export function Err({ e }: { e: string | null }) {
  return e ? <div className="err">Could not load: {e}</div> : null;
}

export function Evidence({ ids }: { ids?: any[] }) {
  if (!ids?.length) return null;
  const list = ids.map((x) => (typeof x === "string" ? x : x.query_id));
  return (
    <details className="exp">
      <summary>Evidence · {list.length} governed queries</summary>
      <div className="row small mono faint" style={{ marginTop: 6 }}>{list.map((q, i) => <span key={i}>{q}</span>)}</div>
    </details>
  );
}

export function Bar({ value, max, color = "var(--s1)" }: { value: number; max: number; color?: string }) {
  return <div className="bar-track"><div className="bar-fill" style={{ width: `${Math.max(0, Math.min(100, (100 * value) / (max || 1)))}%`, background: color }} /></div>;
}
