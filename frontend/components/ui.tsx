"use client";
import { deltaText, fmtUnit } from "@/lib/format";
import { Icon } from "./icons";

const ST_LABEL: Record<string, string> = { ok: "On track", watch: "Watch", breach: "Off target", unknown: "No data" };
const ST_ICON: Record<string, string> = { ok: "✓", watch: "!", breach: "✕", unknown: "" };

export function Status({ s }: { s: string }) {
  return <span className={`st st-${s}`}><span aria-hidden>{ST_ICON[s] ?? ""}</span>{ST_LABEL[s] ?? s}</span>;
}

const SEV_ICON: Record<string, string> = { critical: "▲", high: "◆", medium: "●", low: "○" };
export function Sev({ s }: { s: string }) {
  return <span className={`sev sev-${s}`}><span aria-hidden>{SEV_ICON[s]}</span><span>{s}</span></span>;
}

/** A titled section of a page: a hairline and a heading, no box. */
export function Card({ title, sub, right, children, className = "" }:
  { title?: React.ReactNode; sub?: React.ReactNode; right?: React.ReactNode; children: React.ReactNode; className?: string }) {
  return (
    <section className={"card " + className}>
      {(title || right) && (
        <div className="card-head">
          <div className="grow"><h2>{title}</h2>{sub && <div className="sub">{sub}</div>}</div>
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
  const opts = (options as any[]).map((o) => (Array.isArray(o) ? o : [o, o[0].toUpperCase() + o.slice(1)])) as [T, string][];
  return (
    <div className="seg" role="group" aria-label={label}>
      {opts.map(([v, l]) => <button key={v} type="button" aria-pressed={value === v} className={value === v ? "on" : ""} onClick={() => onChange(v)}>{l}</button>)}
    </div>
  );
}

const LOWER_BETTER = new Set(["fraud_rate_bps", "fraud_loss", "chargeback_rate_bps", "recon_breaks", "p95_latency"]);

/** One cell of a `.kpis` ribbon. */
export function Kpi({ k }: { k: any }) {
  const d = deltaText(k.value, k.baseline, k.unit);
  const up = k.value != null && k.baseline != null ? k.value - k.baseline : 0;
  const good = LOWER_BETTER.has(k.key) ? up < 0 : up > 0;
  const tgt = k.target ? `${k.target.direction === "min" ? "Target ≥" : "Limit ≤"} ${fmtUnit(k.target.target_value, k.unit)}` : null;
  return (
    <div className="kpi">
      <div className="label">{k.label}</div>
      <div className="line"><span className="value">{fmtUnit(k.value, k.unit)}</span><Status s={k.status} /></div>
      <div className="meta">
        {d && <span className={Math.abs(up) < 1e-9 ? "delta-flat" : good ? "delta-good" : "delta-bad"}>{d} vs baseline</span>}
        {tgt && <span title="Demo target, not a real commitment">{tgt}</span>}
      </div>
    </div>
  );
}

/** A ribbon cell for a plain fact. */
export function Fact({ label, children, text = false }: { label: React.ReactNode; children: React.ReactNode; text?: boolean }) {
  return <div className="kpi"><div className="label">{label}</div><div className={"value" + (text ? " text" : "")}>{children}</div></div>;
}

export function Loading({ h = 90 }: { h?: number }) {
  return <div className="skeleton" style={{ height: h }} aria-busy="true" />;
}

export function Err({ e }: { e: string | null }) {
  return e ? <div className="err" role="alert">Could not load: {e}</div> : null;
}

export function Evidence({ ids }: { ids?: any[] }) {
  if (!ids?.length) return null;
  const list = ids.map((x) => (typeof x === "string" ? x : x.query_id));
  return (
    <details className="exp" style={{ marginTop: 36 }}>
      <summary>Evidence: {list.length} governed queries</summary>
      <div className="ids">{list.map((q, i) => <span key={i}>{q}</span>)}</div>
    </details>
  );
}

export { Icon };
