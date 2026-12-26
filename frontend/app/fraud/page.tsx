"use client";
import { useState } from "react";
import { useApi } from "@/lib/api";
import { bps, money, num, pct } from "@/lib/format";
import { Card, Err, Evidence, Kpi, Loading, PageHead, Seg } from "@/components/ui";
import { HBars, LineChart } from "@/components/charts";
import { AgentRun, RunRequest } from "@/components/AgentRun";

export default function Fraud() {
  const [period, setPeriod] = useState("7d");
  const { data, error } = useApi<any>(`/api/v1/fraud?period=${period}`);
  const trend = useApi<any>("/api/v1/trend?metric=fraud_rate_bps&days=30");
  const ov = useApi<any>(`/api/v1/overview?period=${period}`);  // same window: reuse its target-aware KPI statuses
  const K = (key: string) => ov.data?.kpis?.find((k: any) => k.key === key);
  const [run, setRun] = useState<RunRequest | null>(null);
  const c = data?.current, b = data?.baseline;
  return (
    <>
      <PageHead title="Fraud & Risk" sub="Confirmed fraud, what the model missed, and where losses concentrate. The agents recommend; risk analysts decide."
        right={<Seg value={period} options={[["24h", "24h"], ["7d", "7 days"], ["30d", "30 days"]] as any} onChange={setPeriod} label="Period" />} />
      <Err e={error} />
      {!data ? <Loading h={120} /> : (
        <div className="kpis four">
          <Kpi k={K("fraud_rate_bps") ?? { key: "fraud_rate_bps", label: "Fraud rate", unit: "bps", value: c.fraud_rate_bps, baseline: b.fraud_rate_bps, status: "unknown" }} />
          <Kpi k={K("fraud_loss") ?? { key: "fraud_loss", label: "Fraud loss (approved)", unit: "minor", value: c.fraud_loss_minor, baseline: b.fraud_loss_minor, status: "unknown" }} />
          <Kpi k={{ key: "recall", label: "Model recall (caught / all fraud)", unit: "ratio", value: data.model_recall, baseline: null, status: data.model_recall < 0.5 ? "watch" : "ok" }} />
          <Kpi k={K("approval_rate") ?? { key: "approval_rate", label: "Approval rate", unit: "ratio", value: c.approval_rate, baseline: b.approval_rate, status: "unknown" }} />
        </div>
      )}
      <div className="sp" />
      <div className="grid g2">
        <Card title="Fraud rate, 30 days" sub="Daily, basis points of transactions">
          {trend.data ? <LineChart height={200} fmt={(v) => `${Math.round(v)}`} yMin={0}
            series={[{ key: "f", name: "Fraud bps", slot: 8, points: trend.data.series.map((p: any) => ({ t: p.t, v: p.value })) }]} /> : <Loading h={200} />}
        </Card>
        <Card title="Loss by fraud type" sub={`Last ${period}`}>
          {data && <HBars slot={8} rows={data.by_type.map((t: any) => ({ label: t.fraud_type.replace(/_/g, " "), value: t.loss_minor, note: `${t.txns} txns, ${t.flagged} flagged` }))} fmt={(v) => money(v)} />}
        </Card>
      </div>
      <div className="sp" />
      <div className="grid g2">
        <Card title="Merchants with the most fraud loss" sub="Missed = fraud the model did not flag">
          {data && <div className="scroll"><table className="t"><thead><tr><th>Merchant</th><th className="n">Fraud txns</th><th className="n">Missed</th><th className="n">Loss</th></tr></thead>
            <tbody>{data.top_merchants.map((m: any) => <tr key={m.merchant_id}><td>{m.merchant_name} <span className="faint small mono">{m.merchant_id}</span></td>
              <td className="n">{num(m.fraud_txns)}</td><td className="n">{num(m.missed)}</td><td className="n">{money(m.loss_minor)}</td></tr>)}</tbody></table></div>}
        </Card>
        <Card title="Analyst dispositions" sub="Outcome of fraud alerts reviewed by people">
          {data && <HBars slot={1} rows={data.alert_dispositions.map((d: any) => ({ label: d.disposition.replace(/_/g, " "), value: d.n }))} fmt={num} />}
        </Card>
      </div>
      <div className="note">Fraud rate in bps = confirmed fraud transactions per 10,000 transactions ({bps(c?.fraud_rate_bps)} now vs {bps(b?.fraud_rate_bps)} baseline, {pct(c ? c.fraud_rate_bps / 1e4 : null, 2)}).</div>
      <div className="sp" />
      <Card title="Go deeper" sub="Runs the fraud and chargeback agents over the governed tools"
        right={<button className="btn primary" onClick={() => setRun({ pattern: "orchestrator", question: "How is fraud performing and are we missing any fraudulent transactions?" })}>
          Ask the fraud and chargeback agents</button>}>
        {run && <AgentRun req={run} />}
      </Card>
      <Evidence ids={data?.evidence} />
    </>
  );
}
