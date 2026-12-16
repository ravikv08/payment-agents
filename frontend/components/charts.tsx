"use client";
import { useMemo, useRef, useState } from "react";

export type Series = { key: string; name: string; slot: number; points: { t: string; v: number | null }[] };

/** Multi-series line chart: one y-axis, 2px lines, crosshair + tooltip, legend, end labels for <= 4 series. */
export function LineChart({ series, height = 220, fmt = (v: number) => String(v), refLine, refLabel, yMin, yMax, xFmt = (t: string) => t.slice(5, 10) }:
  { series: Series[]; height?: number; fmt?: (v: number) => string; refLine?: number; refLabel?: string; yMin?: number; yMax?: number; xFmt?: (t: string) => string }) {
  const W = 720, H = height, L = 52, R = series.length <= 4 ? 96 : 12, T = 10, B = 24;
  const ref = useRef<HTMLDivElement>(null);
  const [hover, setHover] = useState<number | null>(null);
  const xs = useMemo(() => Array.from(new Set(series.flatMap((s) => s.points.map((p) => p.t)))).sort(), [series]);
  const vals = series.flatMap((s) => s.points.map((p) => p.v)).filter((v): v is number => v != null);
  if (refLine != null) vals.push(refLine);
  if (!xs.length || !vals.length) return <div className="faint small">No data in this window.</div>;
  let lo = yMin ?? Math.min(...vals), hi = yMax ?? Math.max(...vals);
  if (hi === lo) { hi += Math.abs(hi) * 0.05 || 1; lo -= Math.abs(lo) * 0.05 || 1; }
  const pad = (hi - lo) * 0.08, nonNeg = lo >= 0;
  if (yMin == null) lo = nonNeg ? Math.max(0, lo - pad) : lo - pad;
  if (yMax == null) hi += pad;
  const x = (i: number) => L + (xs.length === 1 ? (W - L - R) / 2 : (i * (W - L - R)) / (xs.length - 1));
  const y = (v: number) => T + (H - T - B) * (1 - (v - lo) / (hi - lo));
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => lo + f * (hi - lo));
  const idx = new Map(xs.map((t, i) => [t, i]));
  const step = Math.max(1, Math.ceil(xs.length / 7));
  const path = (s: Series) => {
    let d = "", pen = false;
    for (const p of s.points) {
      if (p.v == null) { pen = false; continue; }
      d += `${pen ? "L" : "M"}${x(idx.get(p.t)!).toFixed(1)},${y(p.v).toFixed(1)}`; pen = true;
    }
    return d;
  };
  const onMove = (e: React.MouseEvent) => {
    const r = ref.current!.getBoundingClientRect();
    const px = ((e.clientX - r.left) / r.width) * W;
    const i = Math.round(((px - L) / (W - L - R)) * (xs.length - 1));
    setHover(Math.max(0, Math.min(xs.length - 1, i)));
  };
  // end labels, nudged apart so they never collide
  const ends = series.map((s) => { const last = [...s.points].reverse().find((p) => p.v != null); return { s, v: last?.v ?? null }; })
    .filter((e) => e.v != null).map((e) => ({ ...e, y: y(e.v!) })).sort((a, b) => a.y - b.y);
  for (let i = 1; i < ends.length; i++) if (ends[i].y - ends[i - 1].y < 13) ends[i].y = ends[i - 1].y + 13;
  const hx = hover != null ? x(hover) : 0;
  return (
    <div className="chart" ref={ref} onMouseMove={onMove} onMouseLeave={() => setHover(null)}>
      <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={series.map((s) => s.name).join(", ")}>
        {ticks.map((v, i) => (
          <g key={i}><line className="gridline" x1={L} x2={W - R} y1={y(v)} y2={y(v)} />
            <text className="axis" x={L - 8} y={y(v) + 4} textAnchor="end">{fmt(v)}</text></g>
        ))}
        {xs.map((t, i) => i % step === 0 && <text key={t} className="axis" x={x(i)} y={H - 6} textAnchor="middle">{xFmt(t)}</text>)}
        {refLine != null && <g><line className="ref" x1={L} x2={W - R} y1={y(refLine)} y2={y(refLine)} />
          {refLabel && <text className="axis" x={L + 4} y={y(refLine) - 5}>{refLabel}</text>}</g>}
        {series.map((s) => <path key={s.key} d={path(s)} fill="none" stroke={`var(--s${s.slot})`} strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" />)}
        {series.length <= 4 && ends.map((e) => (
          <text key={e.s.key} x={W - R + 8} y={e.y + 4} style={{ fill: "var(--ink-2)", fontSize: 11 }}>{e.s.name}</text>
        ))}
        {hover != null && <g>
          <line x1={hx} x2={hx} y1={T} y2={H - B} stroke="var(--line-strong)" />
          {series.map((s) => { const p = s.points.find((q) => q.t === xs[hover]); return p?.v != null &&
            <circle key={s.key} cx={hx} cy={y(p.v)} r={4} fill={`var(--s${s.slot})`} stroke="var(--surface)" strokeWidth={2} />; })}
        </g>}
      </svg>
      {hover != null && (
        <div className="tip" style={{ left: `${(hx / W) * 100}%`, top: 4, transform: hx > W * 0.6 ? "translateX(calc(-100% - 12px))" : "translateX(12px)" }}>
          <div className="faint">{xs[hover].replace("T", " ").slice(0, 16)}</div>
          {series.map((s) => { const p = s.points.find((q) => q.t === xs[hover]);
            return <div key={s.key}><i style={{ display: "inline-block", width: 8, height: 8, borderRadius: 2, background: `var(--s${s.slot})`, marginRight: 6 }} />
              {s.name}: <b>{p?.v != null ? fmt(p.v) : "–"}</b></div>; })}
        </div>
      )}
      {series.length >= 2 && (
        <div className="legend">{series.map((s) => <span key={s.key}><i style={{ background: `var(--s${s.slot})` }} />{s.name}</span>)}</div>
      )}
    </div>
  );
}

export function Sparkline({ values, slot = 1, height = 28 }: { values: (number | null)[]; slot?: number; height?: number }) {
  const v = values.filter((x): x is number => x != null);
  if (v.length < 2) return null;
  const lo = Math.min(...v), hi = Math.max(...v), W = 160;
  const pts = values.map((x, i) => (x == null ? null : `${((i * W) / (values.length - 1)).toFixed(1)},${(height - 3 - ((x - lo) / (hi - lo || 1)) * (height - 6)).toFixed(1)}`)).filter(Boolean);
  return <svg viewBox={`0 0 ${W} ${height}`} style={{ width: "100%", height }} aria-hidden>
    <polyline points={pts.join(" ")} fill="none" stroke={`var(--s${slot})`} strokeWidth={1.5} strokeLinejoin="round" /></svg>;
}

/** Health score: a single hero number with a thin progress ring. Color carries state alongside a text label. */
export function HealthRing({ score, state }: { score: number; state: string }) {
  const r = 46, c = 2 * Math.PI * r, color = score >= 85 ? "var(--good)" : score >= 65 ? "var(--warning)" : "var(--critical)";
  return (
    <div style={{ position: "relative", width: 116, height: 116 }} aria-label={`Health ${score} of 100, ${state}`}>
      <svg viewBox="0 0 116 116" width={116} height={116}>
        <circle cx={58} cy={58} r={r} fill="none" stroke="var(--line)" strokeWidth={7} />
        <circle cx={58} cy={58} r={r} fill="none" stroke={color} strokeWidth={7} strokeLinecap="round"
          strokeDasharray={`${(c * score) / 100} ${c}`} transform="rotate(-90 58 58)" />
      </svg>
      <div style={{ position: "absolute", inset: 0, display: "grid", placeItems: "center", textAlign: "center" }}>
        <div><div className="ring-label">{score}</div><div className="faint" style={{ marginTop: -2, fontSize: 11, lineHeight: 1.1, maxWidth: 72, margin: "0 auto" }}>{state}</div></div>
      </div>
    </div>
  );
}

/** Horizontal bars for a ranked list (one series: no legend). Hover shows the exact value. */
export function HBars({ rows, fmt, slot = 1 }: { rows: { label: string; value: number; note?: string }[]; fmt: (v: number) => string; slot?: number }) {
  const max = Math.max(...rows.map((r) => r.value), 0) || 1;
  return (
    <div className="stack" style={{ gap: 8 }}>
      {rows.map((r) => (
        <div key={r.label} title={`${r.label}: ${fmt(r.value)}`}>
          <div className="row small" style={{ justifyContent: "space-between" }}><span>{r.label}</span><span className="muted">{fmt(r.value)}{r.note ? ` · ${r.note}` : ""}</span></div>
          <div className="bar-track" style={{ height: 6, border: 0 }}><div className="bar-fill" style={{ width: `${(100 * r.value) / max}%`, background: `var(--s${slot})` }} /></div>
        </div>
      ))}
    </div>
  );
}
