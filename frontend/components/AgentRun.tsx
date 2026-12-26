"use client";
import { useEffect, useMemo, useRef, useState } from "react";
import { AgentEvent, getJSON, streamAsk } from "@/lib/api";
import { Ev, ReplayBar, TreeCanvas, reduce, useReplay } from "@/components/AgentTree";

export type RunRequest = { question: string; pattern: "single" | "orchestrator" | "investigator"; alert_id?: string; slow_motion?: number;
  engine?: "custom" | "langgraph"; thread_id?: string };

const PATTERN_LABEL = { single: "Single agent", orchestrator: "Multi-agent orchestrator", investigator: "Recursive investigator", monitor: "Persistent monitor" };

const cap = (t: string) => (t ? t[0].toUpperCase() + t.slice(1) : t);

type Source = { agent?: string; tool: string; query_ids?: string[]; window?: { start?: string | null; end?: string | null } };

const dates = (starts: (string | null | undefined)[], ends: (string | null | undefined)[]) => {
  const a = starts.filter(Boolean).sort()[0]?.slice(0, 10), b = ends.filter(Boolean).sort().at(-1)?.slice(0, 10);
  return !a || !b ? null : a === b ? a : `${a} to ${b}`;
};

/** The queries behind an answer. The period and the number of queries always show; the ids open on demand. */
function Sources({ evidence }: { evidence?: Source[] }) {
  const src = (Array.isArray(evidence) ? evidence : []).filter((e) => e.query_ids?.length);
  if (!src.length) return null;
  const n = new Set(src.flatMap((e) => e.query_ids!)).size;
  const period = dates(src.map((e) => e.window?.start), src.map((e) => e.window?.end));
  return (
    <details className="exp sources" style={{ margin: 0 }}>
      <summary>Evidence: {n} {n === 1 ? "query" : "queries"}{period && `, data from ${period}`}</summary>
      <div className="scroll" style={{ marginTop: 10 }} tabIndex={0} role="region" aria-label="Queries behind this answer">
        <table className="t">
          <thead><tr><th>Tool</th><th>Period</th><th>Query ids</th></tr></thead>
          <tbody>{src.map((e, i) => (
            <tr key={i}>
              <td>{e.tool === "evidence" ? "root-cause search" : e.tool.replace(/#\d+$/, "").replace(/_/g, " ")}{e.agent && <span className="by">{cap(e.agent.replace(/_/g, " "))} agent</span>}</td>
              <td style={{ whiteSpace: "nowrap" }}>{dates([e.window?.start], [e.window?.end]) ?? "Not time-bound"}</td>
              <td className="mono">{e.query_ids!.join(" ")}</td>
            </tr>))}</tbody>
        </table>
      </div>
    </details>
  );
}

/** Executive summary of an agent answer: headline, figures, ranked findings with confidence, actions, caveats. */
export function Summary({ final }: { final: any }) {
  const s = final.summary;
  if (!s) return <div style={{ whiteSpace: "pre-wrap", maxWidth: "90ch" }}>{final.answer}</div>;
  const calls = final.tool_calls == null ? null : Array.isArray(final.tool_calls) ? final.tool_calls.length : Number(final.tool_calls);
  return (
    <div className="stack" style={{ gap: 22, paddingTop: 10 }}>
      <div className="answer">{cap(s.headline)}</div>
      {s.kpis?.length > 0 && <div className="stats">{s.kpis.map((k: any) => <div key={k.key}>{k.label}<b>{k.value}</b></div>)}</div>}
      <div className={s.actions?.length > 0 ? "answer-cols" : ""}>
        <div className="list">
          {s.key_findings.map((f: any, i: number) => (
            <div key={i} className="finding">
              <span><span className={`conf ${f.confidence}`}>{f.confidence}</span></span>
              <div>{f.text}{f.agent !== "agent" && <span className="by">Found by the {f.agent.replace(/_/g, " ")} agent</span>}</div>
            </div>
          ))}
        </div>
        {s.actions?.length > 0 && (
          <div><h3>Recommended actions, for a person to decide</h3>
            <ul className="plain muted">{s.actions.map((a: string, i: number) => <li key={i}>{a}</li>)}</ul></div>
        )}
      </div>
      <div className="row loose small faint">
        {final.confidence_label && <span>Confidence: {final.confidence_label}</span>}
        {calls != null && <span>{calls} tool calls</span>}
        {final.latency_ms != null && <span>{(final.latency_ms / 1000).toFixed(1)} s</span>}
        {s.caveats?.map((c: string, i: number) => <span key={i}>{cap(c)}</span>)}
      </div>
      <details className="exp" style={{ margin: 0 }}>
        <summary>All {s.findings.length} findings</summary>
        <ul className="plain small" style={{ marginTop: 10 }}>{s.findings.map((f: any, i: number) => <li key={i}><b>{cap(f.agent.replace(/_/g, " "))}</b> <span className="muted">{f.text}</span></li>)}</ul>
        {s.notes?.length > 0 && <div className="note">{s.notes.join(" ")}</div>}
      </details>
      <Sources evidence={final.evidence} />
    </div>
  );
}

/** Streams one agent run (or loads a recorded one) and shows the live execution tree, inspector, replay and summary. */
export function AgentRun({ req, onDone, replayRunId }: { req: RunRequest | null; onDone?: (final: any) => void;
  replayRunId?: string | null }) {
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
    <div className="stack">
      <div className="row" style={{ gap: "8px 12px", alignItems: "flex-start" }}>
        <h2 className="run-q">{req?.question ?? events.find((e) => e.kind === "node" && e.question)?.question ?? ""}</h2>
        {pattern && <span className="chip">{(PATTERN_LABEL as any)[pattern] ?? pattern}</span>}
        {final?.engine === "langgraph" && <span className="chip">LangGraph</span>}
        {running && <button className="btn sm" onClick={() => ctl.current?.abort()}>Stop</button>}
      </div>
      {model.plan?.rationale && <div className="small muted" style={{ maxWidth: "110ch" }}>Routing: {model.plan.rationale}{model.plan.agents ? `. Called ${model.plan.agents.map((a: string) => a.replace(/_/g, " ")).join(", ")}.` : ""}</div>}
      {events.length > 0 && <TreeCanvas model={model} selected={selected} onSelect={setSelected} />}
      {events.length > 0 && <ReplayBar events={events} r={r} live={running} recorded={recorded} />}
      {error && <div className="err" role="alert">{error}</div>}
      {final && <Summary final={final} />}
      {final && trace.length > 0 && (
        <details className="exp" style={{ margin: 0 }}><summary>Execution trace: {trace.length} steps (tool calls and agent hand-offs, no private model reasoning)</summary>
          <div className="trace" style={{ marginTop: 10 }} tabIndex={0} role="region" aria-label="Execution trace">{trace.map((t, i) => <div key={i}>{t}</div>)}</div></details>
      )}
    </div>
  );
}
