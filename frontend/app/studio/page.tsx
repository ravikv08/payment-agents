"use client";
import { useMemo, useState } from "react";
import { useApi } from "@/lib/api";
import { Card, PageHead, Seg } from "@/components/ui";
import { AgentRun, RunRequest } from "@/components/AgentRun";
import { Inspector, Model, TreeCanvas } from "@/components/AgentTree";

type P = "single" | "orchestrator" | "investigator" | "monitor";
const PATTERNS = [["orchestrator", "Multi-agent orchestrator"], ["single", "Single agent"], ["investigator", "Recursive investigator"],
  ["monitor", "Persistent monitor"]] as any;
const HELP: Record<P, string> = {
  orchestrator: "The orchestrator routes to the minimum set of specialists (transactions, fraud, disputes, settlement, compliance, network & processor, revenue, knowledge graph), runs independent ones in parallel behind a data-quality gate, then a report, rubric, policy review and independent judge. Agents it does not need are shown as skipped, with the reason.",
  single: "One agent with typed read-only tools. Fast and cheap; best for a focused transactions question.",
  investigator: "Drills into an anomaly level by level (processor, issuer, wallet…), testing and rejecting hypotheses within a depth and tool-call budget. The hypothesis tree grows as it tests.",
  monitor: "A long-running agent: an hourly cursor evaluates rule sets on each completed window, de-duplicates alerts into episodes and escalates high-severity ones to the recursive investigator. Built from the monitor's persisted state.",
};
const EXAMPLES: Record<string, string[]> = {
  orchestrator: ["Give me a full end-to-end Apple Wallet health report for the last 7 days", "Full business health report for the last 30 days",
    "How is fraud performing?", "How are Visa and Mastercard performing?", "Which merchants are least profitable?",
    "Why did the approval rate drop on 2026-12-14?", "Show transaction volume and top merchants",
    "Are any senders sharing the same cards?", "What did incident INC-2041 affect?", "How is S99001 connected to S99004?"],
  single: ["Show transaction volume and top merchants", "Why did approvals dip this week?"],
  investigator: ["Investigate the approval drop on 2026-12-14"],
};

/** Persistent monitor as a tree: trigger -> rule sets -> rules that fired -> alerts -> escalations (all from saved state). */
function monitorModel(d: any): Model {
  const m: Model = { nodes: {}, order: [], hyps: {}, hypOrder: [], pattern: "monitor" };
  const add = (id: string, label: string, kind: string, deps: string[], status: string, detail = "", extra: any = {}) => {
    m.nodes[id] = { id, label, kind, deps, status, detail, tools: [], ...extra }; m.order.push(id);
  };
  const st = d.state ?? {};
  add("trigger", "Hourly schedule", "trigger", [], st.paused ? "needs_review" : "done",
    `cursor ${String(st.cursor ?? "").replace("T", " ").slice(0, 16)} UTC · ${st.ticks ?? 0} windows evaluated${st.paused ? " · PAUSED" : ""}`);
  add("hourly", `Hourly rules (${d.hourly_rules?.length ?? 0})`, "rule", ["trigger"], "done", (d.hourly_rules ?? []).map((r: any) => r.id).join(", "),
    { tools: (d.hourly_rules ?? []).map((r: any) => ({ tool: "window_kpis", args: { rule: r.id, group: r.group }, result: r.description })) });
  add("daily", `Daily rules (${d.daily_rules?.length ?? 0})`, "rule", ["trigger"], "done", (d.daily_rules ?? []).map((r: any) => r.id).join(", "),
    { tools: (d.daily_rules ?? []).map((r: any) => ({ tool: "business_signals", args: { rule: r.id }, result: r.description })) });
  const daily = new Set((d.daily_rules ?? []).map((r: any) => r.id));
  const byRule: Record<string, any[]> = {};
  (d.alerts ?? []).forEach((a: any) => (byRule[a.rule] ??= []).push(a));
  Object.entries(byRule).forEach(([rule, as]) => {
    const open = as.filter((a) => !["resolved", "mitigated"].includes(a.status)).length;
    add("r:" + rule, rule.replace(/_/g, " "), "alert", [daily.has(rule) ? "daily" : "hourly"], open ? "needs_review" : "done",
      `${as.length} alert episode(s), ${open} open: ` + as.map((a) => `${a.entity} (${a.occurrences}×, ${a.status})`).join("; "));
    as.filter((a) => a.investigation_run_id).forEach((a) => add("e:" + a.dedup_key, `Escalated: ${a.entity === "all" ? "Portfolio" : a.entity}`, "recursive", ["r:" + rule], "done",
      `recursive investigator run ${a.investigation_run_id} (replay it from Recent runs)`));
  });
  return m;
}

function MonitorTree() {
  const mon = useApi<any>("/api/v1/monitor");
  const [sel, setSel] = useState<string | null>(null);
  const model = useMemo(() => (mon.data ? monitorModel(mon.data) : null), [mon.data]);
  if (!model) return <div className="small faint">{mon.error ?? "Loading monitor state…"}</div>;
  return (
    <div className="tree-grid">
      <TreeCanvas model={model} selected={sel} onSelect={setSel} />
      <div className="inspector card"><Inspector model={model} id={sel} /></div>
    </div>
  );
}

export default function Studio() {
  const runs = useApi<any[]>("/api/runs?limit=15");
  const [q, setQ] = useState("");
  const [pattern, setPattern] = useState<P>("orchestrator");
  const [slow, setSlow] = useState(false);
  const [req, setReq] = useState<RunRequest | null>(null);
  const [replay, setReplay] = useState<string | null>(null);
  const [engine, setEngine] = useState<"custom" | "langgraph" | null>(null);  // null: the server's default
  const [thread, setThread] = useState<string | null>(null);  // the LangGraph conversation a follow-up continues
  const [next, setNext] = useState("");
  const health = useApi<any>("/api/health");
  const eng = engine ?? health.data?.orchestrator ?? "custom";
  const go = (question = q, p: P = pattern, thread_id?: string) => {
    if (!question.trim() || p === "monitor") return;
    setReplay(null); setNext(""); setThread(null);
    setReq({ question: question.trim(), pattern: p as any, slow_motion: slow ? 0.6 : 0,
             ...(p === "orchestrator" ? { engine: eng, thread_id } : {}) });
  };
  const done = (f: any) => { runs.reload(); setThread((t) => (f.engine === "langgraph" ? f.thread_id : t)); };
  return (
    <>
      <PageHead title="Agent Studio" sub="Ask a question and watch the real execution tree: which agents the orchestrator chose and why the others were skipped, their dependencies, governed tool calls, query ids, quality gates and the grounded summary. Replay any recorded run." />
      <Card>
        <div className="stack" style={{ gap: 10 }}>
          <div className="row"><Seg value={pattern} options={PATTERNS} onChange={(p: P) => { setPattern(p); }} label="Pattern" />
            {pattern !== "monitor" && <label className="small muted row"><input type="checkbox" checked={slow} onChange={(e) => setSlow(e.target.checked)} /> slow motion (server paces events)</label>}</div>
          <div className="small faint">{HELP[pattern]}</div>
          {pattern === "orchestrator" && <div className="row small muted">
            <Seg value={eng} options={[["custom", "Built-in engine"], ["langgraph", "LangGraph"]] as any} onChange={setEngine} label="Engine" />
            {eng === "langgraph" ? "Same agents and checks. Remembers your earlier questions, so you can ask a follow-up." : "The default. Each question stands alone."}</div>}
          {pattern !== "monitor" && <>
            <textarea rows={2} value={q} onChange={(e) => setQ(e.target.value)} placeholder="e.g. Give me a full end-to-end Apple Wallet health report for the last 7 days"
              onKeyDown={(e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) go(); }} />
            <div className="row"><button className="btn primary" onClick={() => go()}>Run</button>
              {(EXAMPLES[pattern] ?? []).map((x) => <button key={x} className="btn sm ghost" onClick={() => { setQ(x); go(x); }}>{x}</button>)}</div>
          </>}
        </div>
      </Card>
      <div className="sp" />
      {pattern === "monitor" ? <Card title="Persistent monitor" sub="Built from the monitor's checkpointed state and alert episodes (not a simulation of its loop)"><MonitorTree /></Card>
        : (req || replay) && <Card title={replay ? "Recorded run" : "Run"}><AgentRun key={replay ?? "live"} req={replay ? null : req} replayRunId={replay} onDone={done} />
          {thread && !replay && <div className="stack" style={{ marginTop: 12, gap: 6 }}>
            <label className="small muted" htmlFor="follow">Ask a follow-up. Only the topic, period and wallet carry over; every figure is looked up again.</label>
            <div className="row"><input id="follow" type="text" maxLength={2000} style={{ flex: 1 }} value={next} onChange={(e) => setNext(e.target.value)} placeholder="And for Google Pay?"
              onKeyDown={(e) => { if (e.key === "Enter") go(next, "orchestrator", thread); }} />
              <button className="btn" onClick={() => go(next, "orchestrator", thread)}>Ask</button></div></div>}</Card>}
      <div className="sp" />
      <Card title="Recent runs" sub="Durable run records. Replay re-renders the recorded event log; nothing is re-executed.">
        <table className="t small"><thead><tr><th>Run</th><th>Pattern</th><th>Question</th><th>Status</th><th /></tr></thead>
          <tbody>{(runs.data ?? []).map((r: any) => <tr key={r.run_id}><td className="mono">{r.run_id}</td><td>{r.pattern}</td>
            <td className="muted">{String(r.question ?? "").slice(0, 100)}</td><td><span className="chip">{r.status}</span></td>
            <td><button className="btn sm" onClick={() => { if (pattern === "monitor") setPattern("orchestrator"); setReq(null); setReplay(r.run_id); }}>Replay</button></td></tr>)}</tbody></table>
      </Card>
    </>
  );
}
