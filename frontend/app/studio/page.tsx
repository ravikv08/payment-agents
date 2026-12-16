"use client";
import { useState } from "react";
import { useApi } from "@/lib/api";
import { Card, PageHead, Seg } from "@/components/ui";
import { AgentRun, RunRequest } from "@/components/AgentRun";

const PATTERNS = [["single", "Single agent"], ["orchestrator", "Multi-agent orchestrator"], ["investigator", "Recursive investigator"]] as any;
const HELP: Record<string, string> = {
  single: "One agent with typed read-only tools. Fast and cheap; best for a focused question.",
  orchestrator: "A planner delegates to transactions, fraud, chargeback and analysis specialists in parallel, then a judge checks grounding.",
  investigator: "Drills into an anomaly level by level (processor, issuer, wallet...), testing and rejecting hypotheses within a tool-call budget.",
};

export default function Studio() {
  const ex = useApi<string[]>("/api/examples");
  const runs = useApi<any[]>("/api/runs?limit=12");
  const [q, setQ] = useState("");
  const [pattern, setPattern] = useState<"single" | "orchestrator" | "investigator">("orchestrator");
  const [slow, setSlow] = useState(false);
  const [req, setReq] = useState<RunRequest | null>(null);
  const go = (question = q) => question.trim() && setReq({ question: question.trim(), pattern, slow_motion: slow ? 0.6 : 0 });
  return (
    <>
      <PageHead title="Agent Studio" sub="Ask a question and watch the execution graph: which agent ran, which governed tools it called, and the grounded summary it produced." />
      <Card>
        <div className="stack" style={{ gap: 10 }}>
          <div className="row"><Seg value={pattern} options={PATTERNS} onChange={setPattern} label="Pattern" />
            <label className="small muted row"><input type="checkbox" checked={slow} onChange={(e) => setSlow(e.target.checked)} /> slow motion</label></div>
          <div className="small faint">{HELP[pattern]}</div>
          <textarea rows={2} value={q} onChange={(e) => setQ(e.target.value)} placeholder="e.g. Why did our card approval rate drop this week?"
            onKeyDown={(e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) go(); }} />
          <div className="row"><button className="btn primary" onClick={() => go()}>Run</button>
            {ex.data?.map((x) => <button key={x} className="btn sm ghost" onClick={() => { setQ(x); go(x); }}>{x}</button>)}
            <button className="btn sm ghost" onClick={() => { setPattern("investigator"); const t = "Investigate the approval drop on 2026-12-14"; setQ(t);
              setReq({ question: t, pattern: "investigator" }); }}>Investigate the approval drop on 2026-12-14</button></div>
        </div>
      </Card>
      <div className="sp" />
      {req && <Card title="Run"><AgentRun req={req} onDone={() => runs.reload()} /></Card>}
      <div className="sp" />
      <Card title="Recent runs" sub="Durable run records (checkpointed; orchestrator runs can be resumed after a crash)">
        <table className="t small"><thead><tr><th>Run</th><th>Pattern</th><th>Question</th><th>Status</th></tr></thead>
          <tbody>{(runs.data ?? []).map((r: any) => <tr key={r.run_id}><td className="mono">{r.run_id}</td><td>{r.pattern}</td>
            <td className="muted">{String(r.question ?? "").slice(0, 110)}</td><td><span className="chip">{r.status}</span></td></tr>)}</tbody></table>
      </Card>
    </>
  );
}
