"use client";
import { useApi } from "@/lib/api";
import { Card, Err, Loading, PageHead } from "@/components/ui";

const fmt = (v: any) => (typeof v === "number" ? (Math.abs(v) <= 1 ? v.toFixed(2) : v.toLocaleString()) : String(v));

export default function Governance() {
  const { data, error } = useApi<any>("/api/v1/governance");
  const ev = data?.evaluations ?? {};
  return (
    <>
      <PageHead title="Evaluations & Governance" sub="Measured evaluation results, the authorization policy that sits outside the model, and the tamper-evident audit trail." />
      <Err e={error} />
      {!data ? <Loading h={300} /> : (
        <>
          <div className="grid g3">
            <Card title="Audit trail"><div className="row"><span className={`st ${data.audit_chain_valid ? "st-ok solid" : "st-breach"}`}>{data.audit_chain_valid ? "✓ Hash chain valid" : "✕ Chain broken"}</span></div>
              <div className="note">{data.audit_records.toLocaleString()} records verified. Metadata only: no prompts or card data are logged.</div></Card>
            <Card title="Controls" ><ul className="plain muted">{data.controls.map((c: string) => <li key={c}>{c}</li>)}</ul></Card>
            <Card title="Monitor evaluation" sub={ev.monitor_eval ? `Measured ${ev.monitor_eval.measured_at}. ${ev.monitor_eval.result.note}` : "Run make eval-monitor"}>
              {ev.monitor_eval && <div className="scroll"><table className="t"><thead><tr><th>Replay</th><th className="n">Alerts</th><th className="n">Recall</th><th className="n">Precision</th><th className="n" title="Alerts seen in 2+ windows, or daily alerts">Confirmed prec.</th></tr></thead>
                <tbody>{ev.monitor_eval.result.runs.map((r: any) => <tr key={r.replay_days}><td>{r.replay_days} days</td><td className="n">{r.alerts}</td>
                  <td className="n">{fmt(r.recall)}</td><td className="n">{fmt(r.precision)}</td><td className="n">{fmt(r.precision_confirmed)}</td></tr>)}</tbody></table></div>}
            </Card>
          </div>
          <div className="sp" />
          <div className="grid g2">
            <Card title="Pattern benchmark" sub={ev.benchmark ? `Measured ${ev.benchmark.measured_at}, mode ${ev.benchmark.result.mode}, in-sample question set` : "Run the benchmark"}>
              {ev.benchmark && <div className="scroll"><table className="t"><thead><tr><th>Pattern</th><th className="n">Fact recall</th><th className="n">Grounded</th><th className="n">Median latency</th><th className="n">Tool calls</th></tr></thead>
                <tbody>{Object.entries(ev.benchmark.result.patterns).map(([k, v]: any) => <tr key={k}><td>{k[0].toUpperCase() + k.slice(1).replace(/_/g, " ")}</td><td className="n">{fmt(v.fact_recall)}</td>
                  <td className="n">{fmt(v.grounded)}</td><td className="n">{v.median_latency_ms} ms</td><td className="n">{v.mean_tool_calls}</td></tr>)}</tbody></table></div>}
            </Card>
            <Card title="Answer quality scorers" sub={ev.last_eval ? `Measured ${ev.last_eval.measured_at}` : "Run make eval"}>
              {ev.last_eval && <table className="t"><tbody>{Object.entries(ev.last_eval.result).map(([k, v]) => <tr key={k}><td>{k[0].toUpperCase() + k.slice(1).replace("/mean", "").replace(/_/g, " ")}</td><td className="n">{fmt(v)}</td></tr>)}</tbody></table>}
            </Card>
          </div>
          <div className="sp" />
          <Card title="Agent authorization policy" sub="Enforced by the tool gateway with scoped tokens; the model cannot grant itself tools. Unity Catalog grants are generated from this table.">
            <div className="scroll"><table className="t"><thead><tr><th>Agent</th><th>Tools</th><th className="n">Call budget</th></tr></thead>
              <tbody>{Object.entries(data.agent_policy).map(([k, v]: any) => <tr key={k}><td><code>{k}</code></td>
                <td>{v.tools.length ? v.tools.map((t: string) => <code key={t} style={{ marginRight: 14, display: "inline-block" }}>{t}</code>) : <span className="faint">none (reasons over specialist outputs only)</span>}</td>
                <td className="n">{v.max_calls ?? "default"}</td></tr>)}</tbody></table></div>
          </Card>
          <div className="sp" />
          <Card title="Recent audit records">
            <div className="trace" style={{ maxHeight: 300 }} tabIndex={0} role="region" aria-label="Recent audit records">{data.recent_audit.map((r: any, i: number) => <div key={i}>{JSON.stringify(r).slice(0, 220)}</div>)}</div>
          </Card>
        </>
      )}
    </>
  );
}
