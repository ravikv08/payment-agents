"use client";
import { useEffect, useMemo, useRef, useState } from "react";

export type Series = { key: string; name: string; slot: number; points: { t: string; v: number | null }[] };

const MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
export const dayLabel = (t: string) => `${MON[Number(t.slice(5, 7)) - 1] ?? ""} ${Number(t.slice(8, 10))}`;

/** Round tick values (1, 2, 2.5 or 5 times a power of ten) covering lo..hi. */
function niceTicks(lo: number, hi: number, n = 4) {
  const raw = (hi - lo) / n, mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((m) => m >= raw * 0.999)!;
  const a = Math.floor(lo / step + 1e-9), b = Math.ceil(hi / step - 1e-9);
  return Array.from({ length: b - a + 1 }, (_, i) => Number(((a + i) * step).toPrecision(12)));
}

/** Multi-series line chart: one y-axis, 2px lines, crosshair + tooltip, end labels for 2-4 series, legend for 2 or more.
    Drawn at its real width, so type stays the same size in every column. */
export function LineChart({ series, height = 220, fmt = (v: number) => String(v), refLine, refLabel, yMin, yMax, xFmt = dayLabel }:
  { series: Series[]; height?: number; fmt?: (v: number) => string; refLine?: number; refLabel?: string; yMin?: number; yMax?: number; xFmt?: (t: string) => string }) {
  const ref = useRef<HTMLDivElement>(null);
  const [W, setW] = useState(640);
  const [hover, setHover] = useState<number | null>(null);
  const xs = useMemo(() => Array.from(new Set(series.flatMap((s) => s.points.map((p) => p.t)))).sort(), [series]);
  const vals = series.flatMap((s) => s.points.map((p) => p.v)).filter((v): v is number => v != null);
  if (refLine != null) vals.push(refLine);
  const empty = !xs.length || !vals.length;
  useEffect(() => {
    if (!ref.current) return;
    const ro = new ResizeObserver(([e]) => setW(Math.max(240, e.contentRect.width)));
    ro.observe(ref.current);
    return () => ro.disconnect();
  }, [empty]);
  if (empty) return <div className="faint small">No data in this window.</div>;
  const endLabels = series.length > 1 && series.length <= 4 && W > 420;
  const H = height, L = 48, R = endLabels ? 112 : 10, T = 10, B = 26;
  let lo = yMin ?? Math.min(...vals), hi = yMax ?? Math.max(...vals);
  if (hi === lo) { hi += Math.abs(hi) * 0.05 || 1; lo -= Math.abs(lo) * 0.05 || 1; }
  const ticks = niceTicks(lo, hi).filter((v) => yMax == null || v <= yMax + 1e-9);
  lo = Math.min(lo, ticks[0]); hi = Math.max(hi, ticks[ticks.length - 1]);
  const x = (i: number) => L + (xs.length === 1 ? (W - L - R) / 2 : (i * (W - L - R)) / (xs.length - 1));
  const y = (v: number) => T + (H - T - B) * (1 - (v - lo) / (hi - lo));
  const idx = new Map(xs.map((t, i) => [t, i]));
  const slot = Math.max(76, Math.max(...xs.slice(0, 12).map((t) => xFmt(t).length)) * 6.5 + 44); // room one x label needs
  const step = Math.max(1, Math.ceil(xs.length / Math.max(2, Math.floor((W - L - R) / slot))));
  const path = (s: Series) => {
    let d = "", pen = false;
    for (const p of s.points) {
      if (p.v == null) { pen = false; continue; }
      d += `${pen ? "L" : "M"}${x(idx.get(p.t)!).toFixed(1)},${y(p.v).toFixed(1)}`; pen = true;
    }
    return d;
  };
  const onMove = (e: React.PointerEvent) => {
    const px = e.clientX - ref.current!.getBoundingClientRect().left;
    const i = Math.round(((px - L) / (W - L - R)) * (xs.length - 1));
    setHover(Math.max(0, Math.min(xs.length - 1, i)));
  };
  // end labels, nudged apart so they never collide, then lifted back inside the plot
  const ends = series.map((s) => { const last = [...s.points].reverse().find((p) => p.v != null); return { s, v: last?.v ?? null }; })
    .filter((e) => e.v != null).map((e) => ({ ...e, y: y(e.v!) })).sort((a, b) => a.y - b.y);
  for (let i = 1; i < ends.length; i++) if (ends[i].y - ends[i - 1].y < 15) ends[i].y = ends[i - 1].y + 15;
  const over = ends.length ? Math.max(0, ends[ends.length - 1].y - (H - B)) : 0;
  ends.forEach((e) => (e.y -= over));
  const hx = hover != null && hover < xs.length ? x(hover) : 0;
  return (
    <div className="chart" ref={ref} onPointerMove={onMove} onPointerLeave={() => setHover(null)}>
      <svg viewBox={`0 0 ${W} ${H}`} height={H} role="img" aria-label={"Line chart: " + series.map((s) => s.name).join(", ")}>
        {ticks.map((v) => (
          <g key={v}><line className="gridline" x1={L} x2={W - R} y1={y(v)} y2={y(v)} />
            <text className="axis" x={L - 10} y={y(v) + 4} textAnchor="end">{fmt(v)}</text></g>
        ))}
        {xs.map((t, i) => i % step === 0 && <text key={t} className="axis" x={x(i)} y={H - 5} textAnchor={i === 0 ? "start" : x(i) > W - R - 16 ? "end" : "middle"}>{xFmt(t)}</text>)}
        {refLine != null && <line className="ref" x1={L} x2={W - R} y1={y(refLine)} y2={y(refLine)} />}
        {series.map((s) => <path key={s.key} d={path(s)} fill="none" stroke={`var(--s${s.slot})`} strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" />)}
        {endLabels && ends.map((e) => <text key={e.s.key} x={W - R + 8} y={e.y + 4} style={{ fill: "var(--ink-2)", fontSize: 12 }}>{e.s.name}</text>)}
        {hover != null && hover < xs.length && <g>
          <line x1={hx} x2={hx} y1={T} y2={H - B} stroke="var(--line-strong)" />
          {series.map((s) => { const p = s.points.find((q) => q.t === xs[hover]); return p?.v != null &&
            <circle key={s.key} cx={hx} cy={y(p.v)} r={4} fill={`var(--s${s.slot})`} stroke="var(--page)" strokeWidth={2} />; })}
        </g>}
      </svg>
      {hover != null && hover < xs.length && (
        <div className="tip" style={{ left: hx, top: 4, transform: hx > W * 0.6 ? "translateX(calc(-100% - 12px))" : "translateX(12px)" }}>
          <div className="faint">{dayLabel(xs[hover])}{xs[hover].length > 10 ? `, ${xs[hover].slice(11, 16)} UTC` : ""}</div>
          {series.map((s) => { const p = s.points.find((q) => q.t === xs[hover]);
            return <div key={s.key} className="key"><i className="swatch" style={{ background: `var(--s${s.slot})` }} />{s.name}<b>{p?.v != null ? fmt(p.v) : "–"}</b></div>; })}
        </div>
      )}
      {(series.length >= 2 || refLabel) && (
        <div className="legend">{series.length >= 2 && series.map((s) => <span key={s.key}><i style={{ background: `var(--s${s.slot})` }} />{s.name}</span>)}
          {refLabel && <span><i style={{ height: 0, borderTop: "1px dashed var(--ink-3)", borderRadius: 0, width: 16 }} />{refLabel}</span>}</div>
      )}
    </div>
  );
}

/** Horizontal bars for a ranked list (one series: no legend). Hover shows the exact value. */
export function HBars({ rows, fmt, slot = 1 }: { rows: { label: string; value: number; note?: string }[]; fmt: (v: number) => string; slot?: number }) {
  const max = Math.max(...rows.map((r) => r.value), 0) || 1;
  return (
    <div className="stack" style={{ gap: 12 }}>
      {rows.map((r) => (
        <div key={r.label} title={`${r.label}: ${fmt(r.value)}`}>
          <div className="row" style={{ justifyContent: "space-between", marginBottom: 4 }}><span>{r.label[0].toUpperCase() + r.label.slice(1)}</span>
            <span>{r.note && <span className="faint small" style={{ marginRight: 12 }}>{r.note}</span>}<b style={{ fontWeight: 550 }}>{fmt(r.value)}</b></span></div>
          <div className="bar-track"><div className="bar-fill" style={{ width: `${(100 * r.value) / max}%`, background: `var(--s${slot})` }} /></div>
        </div>
      ))}
    </div>
  );
}
