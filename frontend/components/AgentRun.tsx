"use client";
import { useEffect, useMemo, useRef, useState } from "react";
import { AgentEvent, getJSON, streamAsk } from "@/lib/api";
import { Ev, Inspector, ReplayBar, TreeCanvas, reduce, useReplay } from "@/components/AgentTree";

export type RunRequest = { question: string; pattern: "single" | "orchestrator" | "investigator"; alert_id?: string; slow_motion?: number;
  engine?: "custom" | "langgraph"; thread_id?: string };

const PATTERN_LABEL = { single: "Single agent", orchestrator: "Multi-agent orchestrator", investigator: "Recursive investigator", monitor: "Persistent monitor" };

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
        {final.tool_calls != null && <span>· {Array.isArray(final.tool_calls) ? final.tool_calls.length : Number(final.tool_calls)} tool calls</span>}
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

/** Streams one agent run (or loads a recorded one) and shows the live execution tree, inspector, replay and summary. */
export function AgentRun({ req, onDone, replayRunId, compact }: { req: RunRequest | null; onDone?: (final: any) => void;
  replayRunId?: string | null; compact?: boolean }) {
  const [events, setEvents] = useState<Ev[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const [selected, setSelected] = useState<string | null>(null);
  const [recorded, setRecorded] = useState<string | undefined>();
  const ctl = useRef<AbortController | null>(null);
  const r = useReplay(events, running);

  useEffect(() => {
    if (!req) return;
    ctl.current?.abort();
    const c = new AbortController();
    ctl.current = c;
    setEvents([]); setError(null); setRunning(true); setSelected(null); setRecorded(undefined); r.setCursor(null); r.setPlaying(false);
    const on = (e: AgentEvent) => {
      setEvents((xs) => [...xs, e]);
      if (e.kind === "final") onDone?.(e);
      else if (e.kind === "error") setError(e.message);
    };
    streamAsk(req, on, c.signal).catch((e) => { if (e.name !== "AbortError") setError(String(e.message || e)); })
      .finally(() => setRunning(false));
    return () => c.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [req]);

  useEffect(() => {
    if (!replayRunId) return;
    ctl.current?.abort();
    setError(null); setSelected(null); setRunning(false);
    getJSON(`/api/runs/${replayRunId}/events`).then((d) => {
      setEvents(d.events ?? []); setRecorded(replayRunId); r.setCursor(1); r.setPlaying(true);
    }).catch((e) => setError(`No recorded events for run ${replayRunId} (${e.message}). Runs from before event recording cannot be replayed.`));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [replayRunId]);

  const shown = useMemo(() => events.slice(0, r.pos), [events, r.pos]);
  const model = useMemo(() => reduce(shown), [shown]);
  const final = model.final;
  const trace = useMemo(() => shown.flatMap((e) => e.kind === "node" && e.detail ? [`${e.node} · ${e.status} · ${e.detail}`]
    : e.kind === "tool_call" ? [`${e.node} → ${e.tool}(${JSON.stringify(e.args ?? {}).slice(0, 90)})`]
    : e.kind === "tool_result" ? [`${e.node} ← ${e.tool}: ${String(e.preview ?? "").slice(0, 110)}`]
    : e.kind === "plan" ? [`plan · ${(e.agents ?? []).join(", ")} · ${e.rationale ?? ""}`]
    : e.kind === "hypothesis" && e.verdict !== "testing" ? [`investigator · hypothesis ${e.dimension}=${e.value ?? "-"} · ${e.verdict}`] : []), [shown]);
  if (!req && !replayRunId) return null;
  const pattern = model.pattern ?? req?.pattern;
  return (
    <div className="stack" style={{ gap: 12 }}>
      <div className="row small">
        {pattern && <span className="chip">{(PATTERN_LABEL as any)[pattern] ?? pattern}</span>}
        {final?.engine === "langgraph" && <span className="chip">LangGraph</span>}
        <span className="muted" style={{ flex: 1 }}>{req?.question ?? events.find((e) => e.kind === "node" && e.question)?.question ?? ""}</span>
        {running && <button className="btn sm" onClick={() => ctl.current?.abort()}>Stop</button>}
      </div>
      {model.plan?.rationale && <div className="small faint">Routing: {model.plan.rationale}{model.plan.agents ? ` → ${model.plan.agents.join(", ")}` : ""}</div>}
      {events.length > 0 && (
        <div className={compact ? "stack" : "tree-grid"}>
          <TreeCanvas model={model} selected={selected} onSelect={setSelected} height={compact ? 480 : 720} />
          <div className="inspector card">{<Inspector model={model} id={selected} />}</div>
        </div>
      )}
      {events.length > 0 && <ReplayBar events={events} r={r} live={running} recorded={recorded} />}
      {error && <div className="err">{error}</div>}
      {final && <Summary final={final} />}
      {final && trace.length > 0 && (
        <details className="exp"><summary>Execution trace · {trace.length} steps (tool calls and agent hand-offs; no private model reasoning)</summary>
          <div className="trace" style={{ marginTop: 6 }}>{trace.map((t, i) => <div key={i}>{t}</div>)}</div></details>
      )}
    </div>
  );
}
