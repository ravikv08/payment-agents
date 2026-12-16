"use client";
import { useEffect, useRef, useState } from "react";
import { AgentEvent, streamAsk } from "@/lib/api";

export type RunRequest = { question: string; pattern: "single" | "orchestrator" | "investigator"; alert_id?: string; slow_motion?: number };

const PATTERN_LABEL = { single: "Single agent", orchestrator: "Multi-agent orchestrator", investigator: "Recursive investigator" };

/** Executive summary of an agent answer: headline, KPI chips, ranked findings with confidence, actions, caveats. */
export function Summary({ final }: { final: any }) {
  const s = final.summary;
  if (!s) return <pre className="small" style={{ whiteSpace: "pre-wrap" }}>{final.answer}</pre>;
  return (
    <div className="stack" style={{ gap: 12 }}>
      <div style={{ fontSize: 15, fontWeight: 600, lineHeight: 1.4 }}>{s.headline}</div>
      {s.kpis?.length > 0 && <div className="row">{s.kpis.map((k: any) => <span key={k.key} className="chip"><span className="faint">{k.label}</span> <b>{k.value}</b></span>)}</div>}
      <div className="list">
        {s.key_findings.map((f: any, i: number) => (
          <div key={i} className="item small">
            <span className={`conf ${f.confidence}`}>{f.confidence}</span>
            <div className="grow">{f.text}</div>
            {f.agent !== "agent" && <span className="faint">{f.agent}</span>}
          </div>
        ))}
      </div>
      {s.actions?.length > 0 && (
        <div><h3 style={{ marginBottom: 4 }}>Recommended actions (a human decides)</h3>
          <ul className="small" style={{ margin: 0, paddingLeft: 18 }}>{s.actions.map((a: string, i: number) => <li key={i}>{a}</li>)}</ul></div>
      )}
      <div className="row small faint">
        {final.confidence_label && <span>Confidence: {final.confidence_label}</span>}
        {final.tool_calls != null && <span>· {final.tool_calls} tool calls</span>}
        {final.latency_ms != null && <span>· {(final.latency_ms / 1000).toFixed(1)} s</span>}
        {s.caveats?.map((c: string, i: number) => <span key={i}>· {c}</span>)}
      </div>
      <details className="exp">
        <summary>All {s.findings.length} findings and evidence</summary>
        <ul className="small" style={{ paddingLeft: 18 }}>{s.findings.map((f: any, i: number) => <li key={i}><b className="faint">{f.agent}</b> {f.text}</li>)}</ul>
        {s.notes?.length > 0 && <div className="small faint">{s.notes.join(" ")}</div>}
        {Array.isArray(final.evidence) && final.evidence.length > 0 && (
          <div className="row small mono faint">{final.evidence.slice(0, 40).map((e: any, i: number) => <span key={i}>{typeof e === "string" ? e : e.query_id}</span>)}</div>
        )}
      </details>
    </div>
  );
}

/** Streams one agent run and shows the execution graph live, then the structured summary. */
export function AgentRun({ req, onDone }: { req: RunRequest | null; onDone?: (final: any) => void }) {
  const [nodes, setNodes] = useState<Record<string, { status: string; detail: string }>>({});
  const [trace, setTrace] = useState<string[]>([]);
  const [final, setFinal] = useState<any>(null);
  const [error, setError] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const ctl = useRef<AbortController | null>(null);

  useEffect(() => {
    if (!req) return;
    ctl.current?.abort();
    const c = new AbortController();
    ctl.current = c;
    setNodes({}); setTrace([]); setFinal(null); setError(null); setRunning(true);
    const on = (e: AgentEvent) => {
      if (e.kind === "node") {
        setNodes((n) => ({ ...n, [e.node]: { status: e.status, detail: e.detail || "" } }));
        if (e.detail) setTrace((t) => [...t, `${e.node} · ${e.status} · ${e.detail}`]);
      } else if (e.kind === "tool_call") setTrace((t) => [...t, `${e.node} → ${e.tool}(${JSON.stringify(e.args ?? {}).slice(0, 90)})`]);
      else if (e.kind === "tool_result") setTrace((t) => [...t, `${e.node} ← ${e.tool}: ${String(e.preview ?? "").slice(0, 110)}`]);
      else if (e.kind === "plan") setTrace((t) => [...t, `plan · ${(e.agents ?? []).join(", ")}`]);
      else if (e.kind === "final") { setFinal(e); onDone?.(e); }
      else if (e.kind === "error") setError(e.message);
    };
    streamAsk(req, on, c.signal).catch((e) => { if (e.name !== "AbortError") setError(String(e.message || e)); })
      .finally(() => setRunning(false));
    return () => c.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [req]);

  if (!req) return null;
  return (
    <div className="stack" style={{ gap: 12 }}>
      <div className="row small">
        <span className="chip">{PATTERN_LABEL[req.pattern]}</span>
        <span className="muted" style={{ flex: 1 }}>{req.question}</span>
        {running && <><span className="dot pulse" /><span className="faint">running</span>
          <button className="btn sm" onClick={() => ctl.current?.abort()}>Stop</button></>}
      </div>
      {Object.keys(nodes).length > 0 && (
        <div className="graph" aria-label="Execution graph">
          {Object.entries(nodes).map(([k, v]) => <span key={k} className={`node ${v.status}`} title={v.detail}>
            {v.status === "done" ? "✓" : v.status === "running" ? "●" : v.status === "error" ? "✕" : "·"} {k.replace(/_/g, " ")}</span>)}
        </div>
      )}
      {trace.length > 0 && !final && <div className="trace">{trace.map((t, i) => <div key={i}>{t}</div>)}</div>}
      {error && <div className="err">{error}</div>}
      {final && <Summary final={final} />}
      {final && trace.length > 0 && (
        <details className="exp"><summary>Execution trace · {trace.length} steps (tool calls and agent hand-offs; no private model reasoning)</summary>
          <div className="trace" style={{ marginTop: 6 }}>{trace.map((t, i) => <div key={i}>{t}</div>)}</div></details>
      )}
    </div>
  );
}
