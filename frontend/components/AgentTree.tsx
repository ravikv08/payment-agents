"use client";
/**
 * Interactive execution tree for agent runs. Everything drawn here comes from events the backend emitted for this
 * run (topology, node, tool_call/tool_result, hypothesis, final). Nothing is inferred or animated ahead of the data:
 * a node is "running" only after the backend said so. Replays re-render the recorded event log; they never re-run agents.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Icon } from "./icons";
import { Seg } from "./ui";

export type Ev = { kind: string; seq?: number; t?: number; [k: string]: any };
type Tool = { tool: string; args?: any; result?: string; async?: boolean; repeat?: boolean };
export type TNode = {
  id: string; label: string; kind: string; deps: string[]; status: string; detail: string; reason?: string;
  t0?: number; t1?: number; tools: Tool[]; summary?: string; rubric?: any; judge?: any; checks?: any[];
  queryIds?: string[]; skipped?: boolean; meta?: any;
};
export type Hyp = { id: string; parent: string | null; depth: number; dimension: string; value: string | null; verdict: string;
  share_of_change?: number; lift?: number; metric_day?: number; metric_baseline?: number; query_ids?: string[]; within?: string };
export type Model = { pattern?: string; nodes: Record<string, TNode>; order: string[]; hyps: Record<string, Hyp>; hypOrder: string[];
  final?: any; plan?: any; error?: string; t0?: number; tNow?: number };

const STATUS: Record<string, string> = { waiting_dep: "waiting", retrying: "running", error: "failed" };
const LABEL: Record<string, string> = { waiting: "Waiting", running: "Running", done: "Completed", skipped: "Skipped",
  failed: "Failed", needs_review: "Human review" };
const KIND: Record<string, string> = { user: "Question", orchestrator: "Planner", agent: "Agent", recursive: "Recursive",
  check: "Code check", report: "Synthesis", eval: "Evaluation", summary: "Output", hypothesis: "Hypothesis",
  trigger: "Trigger", rule: "Rule set", alert: "Alert", group: "Not called" };

function ensure(m: Model, id: string, extra: Partial<TNode> = {}): TNode {
  if (!m.nodes[id]) {
    m.nodes[id] = { id, label: id.replace(/_/g, " "), kind: "agent", deps: [], status: "waiting", detail: "", tools: [], ...extra };
    m.order.push(id);
  }
  return m.nodes[id];
}

/** Fold an event list into the tree model (pure; call with a prefix of the log to replay). */
export function reduce(events: Ev[]): Model {
  const m: Model = { nodes: {}, order: [], hyps: {}, hypOrder: [] };
  for (const e of events) {
    if (e.t != null) { m.t0 = m.t0 ?? e.t; m.tNow = e.t; }
    if (e.kind === "topology") {
      m.pattern = e.pattern;
      for (const n of e.nodes ?? []) {
        const x = ensure(m, n.id);
        Object.assign(x, { label: n.label ?? x.label, kind: n.kind ?? x.kind, deps: n.deps ?? [], skipped: !!n.skipped });
        if (n.skipped) { x.status = "skipped"; x.reason = n.reason; }
      }
    } else if (e.kind === "plan") m.plan = e;
    else if (e.kind === "node") {
      const x = ensure(m, e.node);
      const st = STATUS[e.status] ?? e.status;
      if (st === "running" && x.t0 == null) x.t0 = e.t;
      if (["done", "failed", "skipped", "needs_review"].includes(st)) { x.t1 = e.t; if (x.t0 == null && st !== "skipped") x.t0 = e.t; }
      x.status = st;
      if (e.detail) { x.detail = e.detail; if (st === "skipped") x.reason = e.detail; }
      if (e.summary) x.summary = e.summary;
      if (e.judge) x.judge = e.judge;
      if (e.checks) x.checks = e.checks;
      if (e.query_ids) x.queryIds = e.query_ids;
      if (e.scores) for (const [k, v] of Object.entries(e.scores)) {
        if (k === "summary") x.rubric = v; else if (m.nodes[k]) m.nodes[k].rubric = v;
      }
    } else if (e.kind === "tool_call") ensure(m, e.node).tools.push({ tool: e.tool, args: e.args });
    else if (e.kind === "tool_async") { const t = [...ensure(m, e.node).tools].reverse().find((t) => t.tool === e.tool); if (t) t.async = true; }
    else if (e.kind === "repeat_skipped") ensure(m, e.node).tools.push({ tool: e.tool, args: e.args, repeat: true, result: "repeat skipped (same query already answered)" });
    else if (e.kind === "tool_result") {
      const t = [...ensure(m, e.node).tools].reverse().find((t) => t.tool === e.tool && t.result == null);
      if (t) t.result = String(e.preview ?? "");
    } else if (e.kind === "hypothesis") {
      if (!m.hyps[e.id]) m.hypOrder.push(e.id);
      m.hyps[e.id] = { ...(m.hyps[e.id] ?? {}), ...(e as any) };
    } else if (e.kind === "final") m.final = e;
    else if (e.kind === "error") m.error = e.message;
  }
  return m;
}

// ------------------------------------------------------------------------------------------------ layout
const W = 140, H = 60, GX = 10, GY = 34, HW = 166, HH = 50, TOOL_H = 17, BOTTOM = 44;
const RANK = ["idle", "skip", "done", "review", "active"]; // drawing order, so a live edge is never hidden under a finished one
type Box = { id: string; x: number; y: number; w: number; h: number; hyp?: boolean; group?: boolean };

function layout(m: Model, expanded: Set<string>) {
  const ids = m.order.filter((id) => !m.nodes[id].skipped || expanded.has("__skipped"));
  const skipped = m.order.filter((id) => m.nodes[id].skipped);
  const deps = (id: string) => (id === "__skipped" ? ["orchestrator"] : m.nodes[id].deps).filter((d) => d === "__skipped" || m.nodes[d]);
  const all = [...ids, ...(skipped.length && !expanded.has("__skipped") ? ["__skipped"] : [])];
  const layer: Record<string, number> = {};
  const L = (id: string, seen = new Set<string>()): number => {
    if (layer[id] != null) return layer[id];
    if (seen.has(id)) return 0;
    seen.add(id);
    const ds = deps(id).filter((d) => all.includes(d));
    return (layer[id] = ds.length ? 1 + Math.max(...ds.map((d) => L(d, seen))) : 0);
  };
  all.forEach((id) => L(id));
  const rows: string[][] = [];
  all.forEach((id) => (rows[layer[id]] ??= []).push(id));
  const toolsH = (id: string) => (expanded.has(id) && m.nodes[id]?.tools.length ? 10 + m.nodes[id].tools.length * TOOL_H : 0);
  const maxW = Math.max(...rows.map((r) => r.length * W + (r.length - 1) * GX), W);
  const boxes: Record<string, Box> = {};
  let y = 0;
  // Barycentric placement: a node sits under the mean of its dependencies, so a long edge (e.g. settlement -> report)
  // never runs through an unrelated node (e.g. data_analysis), then overlaps in the row are pushed apart.
  for (const r of rows) {
    if (!r) continue;
    const rw = r.length * W + (r.length - 1) * GX;
    const want = r.map((id, i) => {
      const ds = deps(id).filter((d) => boxes[d]);
      return ds.length && r.length < 3 ? ds.reduce((s, d) => s + boxes[d].x + W / 2, 0) / ds.length - W / 2 : (maxW - rw) / 2 + i * (W + GX);
    });
    const ord = r.map((id, i) => ({ id, x: want[i] })).sort((a, b) => a.x - b.x);
    for (let i = 1; i < ord.length; i++) ord[i].x = Math.max(ord[i].x, ord[i - 1].x + W + GX);
    // a pair pushed apart stays centered under its parent; the "not called" group must not move the main line
    const off = ord.length === 2 && !r.includes("__skipped") && rows.some((q) => q && q.length > 2) ? (want.reduce((s, v) => s + v, 0) - ord.reduce((s, o) => s + o.x, 0)) / 2 : 0;
    ord.forEach((o) => (o.x += off));
    ord.forEach(({ id, x }) => (boxes[id] = { id, x, y, w: W, h: H, group: id === "__skipped" }));
    y += H + Math.max(0, ...r.map(toolsH)) + GY;
  }
  const minX = Math.min(...Object.values(boxes).map((b) => b.x));
  if (minX < 0) Object.values(boxes).forEach((b) => (b.x -= minX));

  // recursive investigator: hypothesis tree to the right, anchored at the investigator's row
  const inv = boxes["investigator"];
  const hyps = Object.values(m.hyps);
  if (inv && hyps.length && expanded.has("investigator:tree")) {
    const kids: Record<string, Hyp[]> = {};
    hyps.forEach((h) => (kids[h.parent ?? "__root"] ??= []).push(h));
    Object.values(kids).forEach((k) => k.sort((a, b) => m.hypOrder.indexOf(a.id) - m.hypOrder.indexOf(b.id)));
    const leaves = (h: Hyp): number => (kids[h.id]?.length ? kids[h.id].reduce((s, c) => s + leaves(c), 0) : 1);
    const x0 = maxW + 90;
    const place = (h: Hyp, x: number, d: number) => {
      const span = leaves(h) * (HW + 14);
      boxes["h:" + h.id] = { id: "h:" + h.id, x: x + span / 2 - HW / 2, y: inv.y + d * (HH + 44), w: HW, h: HH, hyp: true };
      let cx = x;
      for (const c of kids[h.id] ?? []) { place(c, cx, d + 1); cx += leaves(c) * (HW + 14); }
    };
    let cx = x0;
    for (const r of kids["__root"] ?? []) { place(r, cx, 0); cx += leaves(r) * (HW + 14); }
  }
  const edges: { from: string; to: string }[] = [];
  for (const id of all) for (const d of deps(id)) if (boxes[d] && boxes[id]) edges.push({ from: d, to: id });
  for (const h of hyps) {
    const p = h.parent ? "h:" + h.parent : "investigator";
    if (boxes["h:" + h.id] && boxes[p]) edges.push({ from: p, to: "h:" + h.id });
  }
  const vals = Object.values(boxes);
  const bw = Math.max(...vals.map((b) => b.x + b.w), W), bh = Math.max(...vals.map((b) => b.y + b.h + toolsH(b.id)), H);
  return { boxes, edges, bw, bh, skippedCount: skipped.length };
}

/** Right-angled route with rounded corners: down from the parent, along a shared rail above the child's row, down into the child. */
function rail(x1: number, y1: number, x2: number, y2: number, ym = y2 - GY / 2) {
  const dx = x2 - x1, r = Math.min(8, Math.abs(dx) / 2, Math.abs(y2 - ym), Math.abs(ym - y1)), s = Math.sign(dx);
  if (Math.abs(dx) < 1) return `M${x1},${y1}V${y2}`;
  return `M${x1},${y1}V${ym - r}Q${x1},${ym} ${x1 + s * r},${ym}H${x2 - s * r}Q${x2},${ym} ${x2},${ym + r}V${y2}`;
}
/** Break a label into at most two lines that fit a node. */
function lines(s: string, n = 14) {
  const out = [""];
  for (const w of s.split(" ")) {
    const last = out[out.length - 1];
    if (last && (last + " " + w).length > n && out.length < 2) out.push(w); else out[out.length - 1] = last ? last + " " + w : w;
  }
  return out.map((l) => trunc(l, n + 4));
}
const GLYPH: Record<string, string> = { done: "M-4,0L-1,3L4,-3", failed: "M-3.5,-3.5L3.5,3.5M3.5,-3.5L-3.5,3.5", needs_review: "M0,-4.5V1M0,4.2V4.3",
  running: "M4.5,0A4.5,4.5 0 1 1 0,-4.5", skipped: "M-3.5,0H3.5", rejected: "M-3.5,-3.5L3.5,3.5M3.5,-3.5L-3.5,3.5", inconclusive: "M-3.5,0H3.5" };
const Glyph = ({ s, x, y }: { s: string; x: number; y: number }) => GLYPH[s] ? <g transform={`translate(${x},${y})`}><path className="tn-glyph" d={GLYPH[s]} /></g> : null;
/** SVG groups are not focusable by default: make a node behave like a button. */
const press = (label: string, fn: () => void) => ({ role: "button", tabIndex: 0, "aria-label": label, onClick: fn,
  onKeyDown: (e: React.KeyboardEvent) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); fn(); } } });

const fmtS = (ms?: number) => (ms == null ? "" : ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(1)} s`);
const sentence = (s: string) => { const t = s.replace(/_/g, " ").replace(/\bpii\b/, "PII"); return t[0]?.toUpperCase() + t.slice(1); };
const trunc = (s: string, n: number) => (s.length > n ? s.slice(0, n - 1) + "…" : s);
const pct = (x?: number | null, d = 1) => (x == null ? "n/a" : `${(100 * x).toFixed(d)}%`);
const hypStatus = (v: string) => (v === "supported" ? "done" : v === "testing" ? "running" : v === "rejected" ? "rejected" : "inconclusive");

// ------------------------------------------------------------------------------------------------ canvas
/** The run, as a map of who depends on whom or as a timeline of what ran in parallel. Selecting a step opens the inspector. */
export function TreeCanvas({ model, selected, onSelect }: { model: Model; selected: string | null; onSelect: (id: string | null) => void }) {
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set(["investigator:tree"]));
  const { boxes, edges, bw, bh, skippedCount } = useMemo(() => layout(model, expanded), [model, expanded]);
  const outer = useRef<HTMLDivElement>(null);
  const wrap = useRef<HTMLDivElement>(null);
  const [view, setView] = useState({ k: 1, x: 20, y: 60 });
  const [size, setSize] = useState({ w: 1100, h: 560 });
  const [full, setFull] = useState(false);
  const [mode, setMode] = useState<"map" | "time">("map");
  const TOP = size.w < 640 ? 96 : 60; // room for the toolbar, which wraps on a phone
  const timed = model.order.some((id) => model.nodes[id].t0 != null);
  const drag = useRef<{ x: number; y: number; vx: number; vy: number; moved: boolean } | null>(null);
  const userMoved = useRef(false);
  useEffect(() => {
    const ro = new ResizeObserver(([e]) => setSize({ w: e.contentRect.width, h: e.contentRect.height }));
    ro.observe(outer.current!);
    if (outer.current!.clientWidth < 640) setMode("time"); // a phone reads the timeline better than a cropped map
    return () => ro.disconnect();
  }, []);

  // Readable first: never shrink below 0.6 just to fit; pan and zoom cover the rest. The panel is as tall as the run needs.
  const kw = Math.max(0.6, Math.min(1.05, (size.w - 40) / bw));
  const need = mode === "time" ? 84 + 32 * model.order.filter((id) => model.nodes[id].t0 != null).length : bh * kw + TOP + BOTTOM;
  const height = Math.round(Math.min(840, Math.max(selected ? 520 : 320, need)));
  const fit = useCallback(() => {
    const k = Math.max(0.6, Math.min(1.05, (size.w - 40) / bw, (size.h - TOP - BOTTOM) / bh));
    const room = (size.w - bw * k) / 2;  // too wide to fit: a plain run centers on its trunk, a hypothesis tree starts at its root
    setView({ k, x: Object.keys(boxes).some((id) => id.startsWith("h:")) ? Math.max(20, room) : room, y: Math.max(TOP, (size.h - bh * k) / 2) });
  }, [boxes, bw, bh, size, TOP]);
  useEffect(() => { if (!userMoved.current) fit(); }, [fit]);
  useEffect(() => {
    if (!full) return;
    const esc = (e: KeyboardEvent) => e.key === "Escape" && setFull(false);
    window.addEventListener("keydown", esc);
    return () => window.removeEventListener("keydown", esc);
  }, [full]);
  const toggle = (id: string) => setExpanded((s) => { const n = new Set(s); n.has(id) ? n.delete(id) : n.add(id); return n; });

  // Plain scrolling belongs to the page. Zoom needs Ctrl or Cmd (a trackpad pinch sends Ctrl), or full screen.
  useEffect(() => {
    const el = wrap.current;
    if (!el) return;
    const h = (e: WheelEvent) => {
      if (!full && !e.ctrlKey && !e.metaKey) return;
      e.preventDefault();
      const r = el.getBoundingClientRect(), px = e.clientX - r.left, py = e.clientY - r.top;
      userMoved.current = true;
      setView((v) => { const k = Math.min(2.5, Math.max(0.25, v.k * Math.exp(-e.deltaY * 0.0015)));
        return { k, x: px - ((px - v.x) * k) / v.k, y: py - ((py - v.y) * k) / v.k }; });
    };
    el.addEventListener("wheel", h, { passive: false });
    return () => el.removeEventListener("wheel", h);
  }, [full, mode]);
  const zoom = (f: number) => { userMoved.current = true; const el = wrap.current!; const cx = el.clientWidth / 2, cy = el.clientHeight / 2;
    const k = Math.min(2.5, Math.max(0.25, view.k * f)); setView({ k, x: cx - ((cx - view.x) * k) / view.k, y: cy - ((cy - view.y) * k) / view.k }); };

  const st = (id: string) => (id.startsWith("h:") ? hypStatus(model.hyps[id.slice(2)]?.verdict ?? "") : id === "__skipped" ? "skipped" : model.nodes[id]?.status ?? "waiting");
  const now = model.tNow;

  return (
    <div ref={outer} className={`tree-wrap${full ? " full" : ""}`} style={full ? undefined : { height }}>
      <div className="tree-tools">
        {timed && <Seg value={mode} options={[["map", "Map"], ["time", "Timeline"]]} onChange={setMode} label="Run view" />}
        {mode === "map" && Object.keys(model.hyps).length > 0 && <button className="btn sm" onClick={() => toggle("investigator:tree")}>
          {expanded.has("investigator:tree") ? "Hide" : "Show"} hypotheses</button>}
        {mode === "map" && skippedCount > 0 && <button className="btn sm" onClick={() => toggle("__skipped")}>
          {expanded.has("__skipped") ? "Hide" : "Show"} {skippedCount} not called</button>}
        <span className="grow" />
        {mode === "map" && <>
          <button className="btn sm icon" onClick={() => zoom(1.2)} aria-label="Zoom in">+</button>
          <button className="btn sm icon" onClick={() => zoom(1 / 1.2)} aria-label="Zoom out">−</button>
          <button className="btn sm" onClick={() => { userMoved.current = false; fit(); }}>Fit</button></>}
        <button className="btn sm" onClick={() => { setFull((f) => !f); userMoved.current = false; }}>{full ? "Exit full screen" : "Full screen"}</button>
      </div>
      {selected && selected !== "__skipped" && <div className="inspector">
        <button className="btn sm icon close" aria-label="Close details" onClick={() => onSelect(null)}><Icon name="close" /></button>
        <Inspector model={model} id={selected} /></div>}
      {mode === "time" ? <Timeline model={model} selected={selected} onSelect={onSelect} /> : <>
      <div className="tree-legend">
        {["waiting", "running", "done", "skipped", "failed", "needs_review"].map((s) => <span key={s}><i className={`lg ${s}`} />{LABEL[s]}</span>)}
      </div>
      <div ref={wrap} className="tree-canvas"
        onPointerDown={(e) => { if ((e.target as Element).closest("[data-node]")) return; (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
          drag.current = { x: e.clientX, y: e.clientY, vx: view.x, vy: view.y, moved: false }; }}
        onPointerMove={(e) => { const d = drag.current; if (!d) return; d.moved = true; userMoved.current = true;
          setView((v) => ({ ...v, x: d.vx + e.clientX - d.x, y: d.vy + e.clientY - d.y })); }}
        onPointerUp={() => { if (drag.current && !drag.current.moved) onSelect(null); drag.current = null; }}>
        <svg width="100%" height="100%" role="group" aria-label="Agent execution map">
          <g transform={`translate(${view.x},${view.y}) scale(${view.k})`}>
            {edges.map(({ from, to }) => {
              const a = boxes[from], b = boxes[to];
              const side = b.hyp && !a.hyp;
              const x2 = b.x + b.w / 2, y2 = b.y, x1 = side ? a.x + a.w : a.x + a.w / 2;
              const d = side ? `M${x1},${a.y + a.h / 2}H${b.x}` : rail(x1, a.y + a.h, x2, y2, b.hyp ? y2 - 22 : undefined);
              const sb = st(to), sa = st(from);
              const cls = sb === "skipped" ? "skip" : sb === "running" ? "active" : sa === "needs_review" ? "review" : sa === "done" && sb !== "waiting" ? "done" : "idle";
              return { key: from + ">" + to, d, cls };
            }).sort((p, q) => RANK.indexOf(p.cls) - RANK.indexOf(q.cls)).map((e) => <path key={e.key} d={e.d} className={`edge ${e.cls}`} />)}
            {Object.values(boxes).map((b) => {
              if (b.hyp) {
                const h = model.hyps[b.id.slice(2)];
                const s = hypStatus(h.verdict);
                const name = h.dimension === "all" ? "Anomaly confirmed" : `${h.dimension.replace(/_id$/, "").replace(/_/g, " ")}: ${h.value ?? "…"}`;
                return (
                  <g key={b.id} data-node transform={`translate(${b.x},${b.y})`} className={`tn hyp ${s}${selected === b.id ? " sel" : ""}`}
                    {...press(`Hypothesis ${name}, ${h.verdict}`, () => onSelect(b.id))}>
                    <rect width={b.w} height={b.h} rx={8} className="tn-box" />
                    <Glyph s={s} x={b.w - 14} y={17} />
                    <text x={11} y={21} className="tn-label">{trunc(name[0].toUpperCase() + name.slice(1), 22)}</text>
                    <text x={11} y={38} className="tn-sub">{h.verdict[0]?.toUpperCase() + h.verdict.slice(1)}{h.share_of_change != null ? `, ${pct(h.share_of_change, 0)} of drop` : ""}</text>
                  </g>
                );
              }
              if (b.group) {
                return (
                  <g key={b.id} data-node transform={`translate(${b.x},${b.y})`} className="tn skipped" {...press(`Show ${skippedCount} agents not called`, () => toggle("__skipped"))}>
                    <rect width={b.w} height={b.h} rx={8} className="tn-box" />
                    <text x={11} y={22} className="tn-label">{skippedCount} not called</text>
                    <text x={11} y={b.h - 9} className="tn-sub">Show the reason</text>
                  </g>
                );
              }
              const n = model.nodes[b.id];
              const s = n.status;
              const dur = n.t0 != null ? ((n.t1 ?? (s === "running" ? now : n.t0)) ?? n.t0) - n.t0 : undefined;
              const open = expanded.has(n.id);
              const time = dur != null && s !== "skipped" && n.kind !== "user" ? fmtS(dur * 1000) : "";
              return (
                <g key={b.id} data-node transform={`translate(${b.x},${b.y})`} className={`tn ${s} k-${n.kind}${selected === n.id ? " sel" : ""}`}>
                  <g {...press(`${n.label}, ${LABEL[s] ?? s}${time ? `, ${time}` : ""}`, () => onSelect(n.id))}>
                  <rect width={b.w} height={b.h} rx={8} className="tn-box" />
                  <Glyph s={s} x={b.w - 14} y={16} />
                  {lines(n.label).map((l, i) => <text key={i} x={11} y={20 + i * 14} className="tn-label">{l}</text>)}
                  <text x={11} y={b.h - 9} className="tn-sub">{time && n.tools.length ? time : `${KIND[n.kind] ?? n.kind}${time ? `, ${time}` : ""}`}</text>
                  </g>
                  {n.tools.length > 0 && (
                    <g {...press(`${open ? "Hide" : "Show"} ${n.tools.length} tool calls of ${n.label}`, () => toggle(n.id))} aria-expanded={open}>
                      <rect x={b.w - 58} y={b.h - 22} width={56} height={22} fill="transparent" />
                      <text x={b.w - 10} y={b.h - 9} textAnchor="end" className="tn-tools">{n.tools.length} {n.kind === "rule" ? "rule" : "tool"}{n.tools.length > 1 ? "s" : ""}</text>
                    </g>
                  )}
                  {open && n.tools.length > 0 && (
                    <g transform={`translate(10,${b.h + 6})`}>
                      <rect x={-4} y={-5} width={b.w - 12} height={n.tools.length * TOOL_H + 4} className="tn-list" />
                      <line x1={0} y1={-6} x2={0} y2={n.tools.length * TOOL_H - 4} className="tn-stem" />
                      {n.tools.map((t, i) => (
                        <text key={i} x={10} y={i * TOOL_H + 8} className={`tn-tool${t.result == null ? " pending" : ""}`}>
                          {trunc(t.tool, 19)}{t.result == null ? "…" : ""}</text>
                      ))}
                    </g>
                  )}
                </g>
              );
            })}
          </g>
        </svg>
      </div></>}
    </div>
  );
}

/** Every step on one clock: bars that overlap ran in parallel. */
function Timeline({ model, selected, onSelect }: { model: Model; selected: string | null; onSelect: (id: string) => void }) {
  const rows = model.order.map((id) => model.nodes[id]).filter((n) => n.t0 != null && n.kind !== "user").sort((a, b) => a.t0! - b.t0!);
  const t0 = model.t0 ?? 0, end = Math.max(...rows.map((n) => n.t1 ?? model.tNow ?? n.t0!), t0 + 0.001), span = end - t0;
  return (
    <div className="tl">
      {rows.map((n) => {
        const to = n.t1 ?? model.tNow ?? n.t0!;
        return (
          <button type="button" key={n.id} className={selected === n.id ? "sel" : ""} onClick={() => onSelect(n.id)}>
            <span>{n.label}</span>
            <span className="track"><i className={n.status} style={{ left: `${Math.min(99.4, (100 * (n.t0! - t0)) / span)}%`, width: `${(100 * (to - n.t0!)) / span}%` }} /></span>
            <span className="dur">{fmtS((to - n.t0!) * 1000)}</span>
          </button>
        );
      })}
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ inspector
export function Inspector({ model, id }: { model: Model; id: string | null }) {
  if (!id) return null;
  if (id.startsWith("h:")) {
    const h = model.hyps[id.slice(2)];
    if (!h) return null;
    return (
      <div className="stack" style={{ gap: 8 }}>
        <div className="small faint">Hypothesis at depth {h.depth}</div>
        <div style={{ fontWeight: 600, fontSize: 16 }}>{h.dimension === "all" ? "Anomaly confirmation" : `${h.dimension} = ${h.value ?? "…"}`}</div>
        <div className="small">Verdict: <b>{h.verdict}</b>, tested within {h.within || "all traffic"}</div>
        <table className="t small"><tbody>
          <tr><td>Share of the drop explained</td><td className="n">{pct(h.share_of_change, 0)}</td></tr>
          <tr><td>Lift vs volume share</td><td className="n">{h.lift ?? "n/a"}</td></tr>
          <tr><td>Metric on the day</td><td className="n">{pct(h.metric_day, 2)}</td></tr>
          <tr><td>Baseline</td><td className="n">{pct(h.metric_baseline, 2)}</td></tr>
        </tbody></table>
        <div className="small faint">Rule: supported when it explains enough of the drop with lift above the playbook threshold; children are only explored under a supported node, within the depth and tool-call budget.</div>
        {h.query_ids?.length ? <div className="row small mono faint">{h.query_ids.map((q) => <span key={q}>{q}</span>)}</div> : null}
      </div>
    );
  }
  if (id === "__skipped") return null;
  const n = model.nodes[id];
  if (!n) return null;
  const dur = n.t0 != null && n.t1 != null ? (n.t1 - n.t0) * 1000 : null;
  const start = n.t0 != null && model.t0 != null ? (n.t0 - model.t0) * 1000 : null;
  const qids = [...(n.queryIds ?? []), ...n.tools.flatMap((t) => (t.result ?? "").match(/q_[0-9a-f]{12}/g) ?? [])];
  return (
    <div className="stack" style={{ gap: 10 }}>
      <div className="small faint">{KIND[n.kind] ?? n.kind}</div>
      <div className="row"><b style={{ fontSize: 16 }}>{n.label}</b><span className={`pill ${n.status}`}>{LABEL[n.status] ?? n.status}</span></div>
      {(n.reason || (n.detail && !n.checks)) && <div className="small">{n.status === "skipped" ? <><b>Why skipped:</b> {n.reason}</> : n.detail}</div>}
      <div className="small muted">
        {start != null && <div>Started after {fmtS(start)}{dur != null && <>, took {fmtS(dur)}</>}</div>}
        {n.deps.length > 0 && <div>Waited for {n.deps.map((d) => model.nodes[d]?.label ?? d).join(", ")}</div>}
      </div>
      {n.tools.length > 0 && (
        <div><h3>Governed tool calls ({n.tools.length})</h3>
          <div className="list small">{n.tools.map((t, i) => (
            <div key={i} className="item" style={{ display: "block" }}>
              <div className="mono"><b>{t.tool}</b>{t.async ? <span className="faint"> async</span> : null}{t.repeat ? <span className="faint"> repeat skipped</span> : null}</div>
              <div className="mono faint" style={{ wordBreak: "break-all" }}>{JSON.stringify(t.args ?? {})}</div>
              <div className="mono faint" style={{ wordBreak: "break-all" }}>{t.result == null ? "running…" : trunc(t.result, 140)}</div>
            </div>))}</div></div>
      )}
      {qids.length > 0 && <div><h3>Evidence (query ids)</h3><div className="ids">{[...new Set(qids)].slice(0, 30).map((q) => <span key={q}>{q}</span>)}</div></div>}
      {n.summary && <div><h3>Findings</h3><pre className="small" style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere", margin: 0, fontFamily: "inherit" }}>{n.summary}</pre></div>}
      {n.rubric && <div><h3>Rubric</h3><div className="row small">{Object.entries(n.rubric).filter(([k]) => k !== "ungrounded").map(([k, v]) =>
        <span key={k} className="chip">{k.replace(/_/g, " ")} <b>{typeof v === "number" ? v.toFixed(2) : String(v)}</b></span>)}</div>
        {n.rubric.ungrounded?.length > 0 && <div className="small" style={{ color: "var(--critical)" }}>Ungrounded: {n.rubric.ungrounded.join(", ")}</div>}</div>}
      {n.judge && <div><h3>Judge</h3><div className="row small">{["relevance", "clarity", "honesty"].map((k) =>
        <span key={k} className="chip">{k} <b>{n.judge[k]}/5</b></span>)}</div><div className="small muted">{n.judge.rationale}</div></div>}
      {n.checks && <div><h3>Checks (deterministic code)</h3>
        <div className="list small">{n.checks.map((c: any) => <div key={c.check} className="item" style={{ display: "block", padding: "8px 0" }}>
          <div className="row" style={{ justifyContent: "space-between" }}><b>{sentence(c.check)}</b>
            <span className={`pill ${c.status === "pass" ? "done" : c.status === "fail" ? "failed" : "needs_review"}`}>{sentence(c.status)}</span></div>
          <div className="muted" style={{ overflowWrap: "anywhere" }}>{c.detail}</div></div>)}</div></div>}
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ replay control
export const SPEEDS = [0.25, 0.5, 1, 2, 4];
export function useReplay(events: Ev[], live: boolean) {
  const [cursor, setCursor] = useState<number | null>(null); // null = follow the end of the log
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(1);
  const pos = cursor ?? events.length;
  useEffect(() => {
    if (!playing) return;
    if (pos >= events.length) { setPlaying(false); setCursor(null); return; }
    const a = events[pos - 1]?.t, b = events[pos]?.t;
    const gap = a != null && b != null ? (b - a) * 1000 : 120;
    const delay = Math.min(1400, Math.max(60, gap)) / speed;
    const t = setTimeout(() => setCursor(pos + 1), delay);
    return () => clearTimeout(t);
  }, [playing, pos, events, speed]);
  const play = () => { if (live) return; if (pos >= events.length) setCursor(1); setPlaying(true); };
  return { pos, cursor, setCursor, playing, setPlaying, play, speed, setSpeed };
}

export function ReplayBar({ events, r, live, recorded }: { events: Ev[]; r: ReturnType<typeof useReplay>; live: boolean; recorded?: string }) {
  const t0 = events[0]?.t, tc = events[Math.max(0, r.pos - 1)]?.t;
  return (
    <div className="replay">
      <button className="btn icon" disabled={live} onClick={() => { r.setPlaying(false); r.setCursor(1); }} aria-label="Restart"><Icon name="restart" /></button>
      <button className="btn" disabled={live} onClick={() => (r.playing ? r.setPlaying(false) : r.play())}>{r.playing ? "Pause" : "Replay"}</button>
      <select value={r.speed} onChange={(e) => r.setSpeed(Number(e.target.value))} aria-label="Replay speed">
        {SPEEDS.map((s) => <option key={s} value={s}>{s < 1 ? `${s}× slow motion` : `${s}×`}</option>)}</select>
      <input type="range" min={1} max={Math.max(1, events.length)} value={r.pos} disabled={live} aria-label="Replay position"
        onChange={(e) => { r.setPlaying(false); const v = Number(e.target.value); r.setCursor(v >= events.length ? null : v); }} />
      <span className="pos">Event {r.pos} of {events.length}{t0 != null && tc != null ? `, ${(tc - t0).toFixed(2)} s` : ""}</span>
      {live ? <span className="chip live"><span className="dot pulse" />Live run</span>
        : <span className="chip" title="Re-renders the recorded event log; no agent, tool or query is re-executed">{recorded ? `Recorded run ${recorded}` : "Recorded"}, replay only</span>}
    </div>
  );
}
