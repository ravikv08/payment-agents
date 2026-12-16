"use client";
import { Suspense, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { useApi } from "@/lib/api";
import { NETWORK_NAME, bps, money, num, pct } from "@/lib/format";
import { Card, Err, Evidence, Kpi, Loading, PageHead, Seg, Status } from "@/components/ui";
import { HBars, LineChart } from "@/components/charts";
import { AgentRun, RunRequest } from "@/components/AgentRun";

function Profile({ id, period }: { id: string; period: string }) {
  const { data, error } = useApi<any>(`/api/v1/merchants/${id}?period=${period}`);
  const [run, setRun] = useState<RunRequest | null>(null);
  if (error) return <Err e={error} />;
  if (!data) return <Loading h={300} />;
  const m = data.merchant, c = data.current, b = data.baseline, h = data.health;
  const k = (key: string, label: string, unit: string, st = "ok") => ({ key, label, unit, value: c[key], baseline: b[key], status: st });
  const mixRows = Object.values(data.mix.reduce((acc: any, r: any) => {
    const n = NETWORK_NAME[r.network] ?? r.network; (acc[n] ??= { label: n, value: 0 }).value += r.txns; return acc; }, {})) as any[];
  return (
    <div className="stack">
      <Card title={<>{m.merchant_name} <span className="faint small mono">{m.merchant_id}</span></>}
        sub={`${m.archetype} · ${m.pricing_plan} plan · sponsor bank: ${m.sponsor_bank_name} · client since ${String(m.onboarded_at).slice(0, 10)}`}
        right={<button className="btn sm primary" onClick={() => setRun({ pattern: "orchestrator",
          question: `Give me a full end-to-end health report for the last 7 days, focusing on merchant ${m.merchant_name} (${m.merchant_id})` })}>Deep-dive with agents</button>}>
        <div className="row" style={{ alignItems: "flex-start", flexWrap: "nowrap" }}>
          <Status s={h.status} />
          <div><div style={{ fontWeight: 600 }}>{h.headline}</div>
            <ul className="small muted" style={{ margin: "4px 0 0", paddingLeft: 18 }}>{h.lines.map((l: string, i: number) => <li key={i}>{l}</li>)}</ul>
            <div className="small faint">Daily health summary · template over measured metrics</div></div>
        </div>
        {run && <><div className="sp" /><AgentRun req={run} /></>}
      </Card>
      <div className="kpis">
        <Kpi k={k("txns", "Transactions", "count")} />
        <Kpi k={k("approval_rate", "Approval rate", "ratio", (c.approval_rate ?? 1) < (b.approval_rate ?? 0) - 0.05 ? "breach" : (c.approval_rate ?? 1) < (b.approval_rate ?? 0) - 0.02 ? "watch" : "ok")} />
        <Kpi k={k("approved_minor", "Approved value", "minor")} />
        <Kpi k={k("net_revenue_minor", "Net revenue", "minor")} />
        <Kpi k={k("fraud_rate_bps", "Fraud rate", "bps")} />
        <Kpi k={k("take_rate_bps", "Take rate", "bps")} />
      </div>
      <div className="grid g2">
        <Card title="Approval rate, 30 days" sub="Daily">
          <LineChart height={180} fmt={(v) => pct(v, 0)} yMax={1} series={[{ key: "a", name: "Approval", slot: 1,
            points: data.daily.map((d: any) => ({ t: d.day, v: d.approval_rate })) }]} />
        </Card>
        <Card title="Revenue, 30 days" sub="Daily merchant fees">
          <LineChart height={180} fmt={(v) => money(v)} yMin={0} series={[{ key: "r", name: "Revenue", slot: 1,
            points: data.daily.map((d: any) => ({ t: d.day, v: d.revenue_minor })) }]} />
        </Card>
      </div>
      <div className="grid g3">
        <Card title="Network mix" sub={`Transactions, last ${period}`}><HBars rows={mixRows.sort((a, z) => z.value - a.value)} fmt={num} /></Card>
        <Card title="Declines by code" sub={`Last ${period}`}><HBars rows={data.declines.slice(0, 6).map((d: any) => ({ label: `code ${d.decline_code}`, value: d.n }))} fmt={num} /></Card>
        <Card title="Disputes and settlement" sub="Last 30 days">
          <table className="t small"><tbody>
            <tr><td className="faint">Disputes</td><td className="n">{num(data.chargebacks_30d.disputes ?? 0)}</td></tr>
            <tr><td className="faint">Disputed value</td><td className="n">{money(data.chargebacks_30d.disputed_minor ?? 0)}</td></tr>
            <tr><td className="faint">Settlement batches</td><td className="n">{num(data.settlement_30d.batches ?? 0)}</td></tr>
            <tr><td className="faint">On time</td><td className="n">{pct(data.settlement_30d.on_time_rate)}</td></tr>
            <tr><td className="faint">Reconciliation breaks</td><td className="n">{money(data.settlement_30d.break_minor ?? 0)}</td></tr>
            <tr><td className="faint">Pricing</td><td className="n small">push {money(m.push_fee_minor)} + {m.push_fee_bps} bps · pull {m.pull_fee_bps} bps + {money(m.pull_fee_fixed_minor)}</td></tr>
          </tbody></table>
        </Card>
      </div>
      <Evidence ids={data.evidence} />
    </div>
  );
}

function Merchants() {
  const sp = useSearchParams();
  const router = useRouter();
  const id = sp.get("id");
  const [period, setPeriod] = useState("7d");
  const { data, error } = useApi<any>(`/api/v1/merchants?period=${period}`);
  return (
    <>
      <PageHead title="Merchant Intelligence"
        sub="Top 10 merchant clients by revenue. Names are fictional, with an archetype label describing the kind of business; no real company's data is shown."
        right={<Seg value={period} options={[["24h", "24h"], ["7d", "7 days"], ["30d", "30 days"]] as any} onChange={setPeriod} label="Period" />} />
      <Err e={error} />
      <Card title="Top 10 clients" sub={data?.selection_rule}>
        {!data ? <Loading h={300} /> : (
          <div className="scroll"><table className="t">
            <thead><tr><th>Client</th><th>Archetype</th><th className="n">Txns</th><th className="n">Approval</th><th>Status</th>
              <th className="n">Revenue</th><th className="n">Margin</th><th className="n">Fraud</th><th className="n">Disputes</th><th className="n">Settled on time</th></tr></thead>
            <tbody>{data.merchants.map((m: any) => (
              <tr key={m.merchant_id} className={"click " + (id === m.merchant_id ? "sel" : "")}
                onClick={() => router.push(`/merchants/?id=${m.merchant_id}`, { scroll: false })}>
                <td><b>{m.merchant_name}</b>{m.name_flagged && <span className="chip small" title="The stored name contained instruction-like text and was sanitised" style={{ marginLeft: 6 }}>name sanitised</span>}
                  <div className="small faint mono">{m.merchant_id}</div></td>
                <td className="small muted">{m.archetype}</td>
                <td className="n">{num(m.txns)}</td><td className="n">{pct(m.approval_rate)}</td><td><Status s={m.approval_status} /></td>
                <td className="n">{money(m.revenue_minor)}</td><td className="n">{pct(m.net_margin_rate, 0)}</td>
                <td className="n">{bps(m.fraud_rate_bps)}</td><td className="n">{m.chargebacks}</td><td className="n">{pct(m.settlement?.on_time_rate, 0)}</td>
              </tr>))}</tbody>
          </table></div>
        )}
      </Card>
      <div className="sp" />
      {id ? <Profile id={id} period={period} /> : <div className="banner">Select a client to see its profile, trends and daily health summary.</div>}
    </>
  );
}

export default function Page() {
  return <Suspense fallback={<Loading h={300} />}><Merchants /></Suspense>;
}
