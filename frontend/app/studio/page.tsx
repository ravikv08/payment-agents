"use client";
import { useEffect, useMemo, useRef, useState } from "react";
import { useApi } from "@/lib/api";
import { Card, Loading, PageHead, Seg } from "@/components/ui";
import { Icon, IconName } from "@/components/icons";
import { AgentRun, RunRequest } from "@/components/AgentRun";
import { Model, TreeCanvas } from "@/components/AgentTree";

type P = "single" | "orchestrator" | "investigator" | "monitor";
const PATTERNS: [P, string][] = [["orchestrator", "Multi-agent orchestrator"], ["single", "Single agent"], ["investigator", "Recursive investigator"],
  ["monitor", "Persistent monitor"]];
const LABEL = Object.fromEntries(PATTERNS) as Record<string, string>;
const HELP: Record<P, string> = {
  orchestrator: "Picks only the specialists a question needs and runs them in parallel behind a data-quality gate. A report, a grounding rubric, a policy review and an independent judge follow. Agents it did not call are shown with the reason.",
  single: "One agent with typed, read-only tools. Fast and cheap, and best for a focused question about transactions.",
  investigator: "Drills into an anomaly level by level (processor, issuer, wallet), testing and rejecting hypotheses within a depth and tool-call budget. The hypothesis tree grows as it tests.",
  monitor: "A long-running agent. An hourly cursor evaluates rules on each completed window, groups alerts into episodes and escalates serious ones to the recursive investigator. Drawn from its saved state.",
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
    add("r:" + rule, rule[0].toUpperCase() + rule.slice(1).replace(/_/g, " "), "alert", [daily.has(rule) ? "daily" : "hourly"], open ? "needs_review" : "done",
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
  if (!model) return mon.error ? <div className="err" role="alert">{mon.error}</div> : <Loading h={320} />;
  return <TreeCanvas model={model} selected={sel} onSelect={setSel} />;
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
  // A link from the front page names a question. It runs by itself only on the stand-in: a link must never spend on a model.
  const linked = useRef(false);
  useEffect(() => {
    if (linked.current || !health.data) return;
    linked.current = true;
    const u = new URLSearchParams(window.location.search), ask = (u.get("ask") ?? "").slice(0, 2000), p = u.get("pattern") as P;
    const known = PATTERNS.some(([k]) => k === p) ? p : pattern;
    setPattern(known); setQ(ask);
    if (ask && health.data.llm === "standin") go(ask, known);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [health.data]);
  const done = (f: any) => { runs.reload(); setThread((t) => (f.engine === "langgraph" ? f.thread_id : t)); };
  return (
    <>
      <PageHead title="Agent Studio" sub="Ask about payments and watch the agents work: who was called, what they queried, how the answer was checked." />
      <div className="patterns" role="group" aria-label="Agent pattern">
        {PATTERNS.map(([p, l]) => <button key={p} type="button" aria-pressed={pattern === p} className={pattern === p ? "on" : ""} onClick={() => setPattern(p)}>
          <Icon name={p as IconName} size={26} />{l}</button>)}
      </div>
      <p className="about">{HELP[pattern]}</p>
      {pattern !== "monitor" && <>
        <div className="composer">
          <textarea rows={2} value={q} maxLength={2000} aria-label="Question" onChange={(e) => setQ(e.target.value)} placeholder="Give me a full end-to-end Apple Wallet health report for the last 7 days"
            onKeyDown={(e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) go(); }} />
          <div className="bar">
            {pattern === "orchestrator" && <Seg value={eng} options={[["custom", "Built-in engine"], ["langgraph", "LangGraph"]] as any} onChange={setEngine} label="Engine" />}
            <label className="check" title="The server paces the events so each step can be followed"><input type="checkbox" checked={slow} onChange={(e) => setSlow(e.target.checked)} />Slow motion</label>
            {pattern === "orchestrator" && <span className="small faint">{eng === "langgraph" ? "Same agents and checks. Remembers earlier questions, so you can follow up." : "Each question stands alone."}</span>}
            <span className="grow" />
            <button className="btn primary" title="Ctrl or Cmd + Enter" onClick={() => go()}>Run</button>
          </div>
        </div>
        <div className="asks">{(EXAMPLES[pattern] ?? []).map((x) => <button key={x} type="button" onClick={() => { setQ(x); go(x); }}>{x}</button>)}</div>
      </>}
      <div className="sp" />
      {pattern === "monitor" ? <Card title="Persistent monitor" sub="Built from the monitor's checkpointed state and alert episodes, not a simulation of its loop"><MonitorTree /></Card>
        : (req || replay) && <Card title={replay ? "Recorded run" : undefined}><AgentRun key={replay ?? "live"} req={replay ? null : req} replayRunId={replay} onDone={done} />
          {thread && !replay && <div className="stack" style={{ marginTop: 22, gap: 8 }}>
            <label className="small muted" htmlFor="follow">Ask a follow-up. Only the topic, period and wallet carry over; every figure is looked up again.</label>
            <div className="ask-bar"><input id="follow" type="text" maxLength={2000} value={next} onChange={(e) => setNext(e.target.value)} placeholder="And for Google Pay?"
              onKeyDown={(e) => { if (e.key === "Enter") go(next, "orchestrator", thread); }} />
              <button className="btn primary" onClick={() => go(next, "orchestrator", thread)}>Ask</button></div></div>}</Card>}
      {(pattern === "monitor" || req || replay) && <div className="sp" />}
      <Card title="Recent runs" sub="Durable run records. Replay re-renders the recorded event log; nothing is re-executed.">
        {runs.data?.length === 0 && <div className="muted">No runs yet. Ask a question above, or pick one of the examples.</div>}
        {!!runs.data?.length && <div className="scroll"><table className="t"><thead><tr><th>Question</th><th>Pattern</th><th>Status</th><th>Run</th><th /></tr></thead>
          <tbody>{runs.data.map((r: any) => <tr key={r.run_id}><td className="t1" style={{ minWidth: 220 }}>{String(r.question ?? "").slice(0, 100)}</td>
            <td className="muted" style={{ whiteSpace: "nowrap" }}>{LABEL[r.pattern] ?? r.pattern}</td>
            <td><span className={`pill ${r.status === "completed" ? "done" : r.status === "failed" ? "failed" : r.status === "running" ? "running" : ""}`}>{r.status[0].toUpperCase() + r.status.slice(1).replace(/_/g, " ")}</span></td>
            <td className="mono faint">{r.run_id}</td>
            <td className="n"><button className="btn sm" onClick={() => { if (pattern === "monitor") setPattern("orchestrator"); setReq(null); setReplay(r.run_id); }}>Replay</button></td></tr>)}</tbody></table></div>}
      </Card>
    </>
  );
}
