"use client";
import { useState } from "react";
import { useApi } from "@/lib/api";
import { NETWORK_NAME, NETWORK_SLOT, bps, money, ms, num, pct, when } from "@/lib/format";
import { Card, Err, Evidence, Loading, PageHead, Seg, Status } from "@/components/ui";
import { LineChart } from "@/components/charts";

const CATS = ["debit", "credit", "prepaid", "commercial"];

export default function Networks() {
  const [period, setPeriod] = useState("7d");
  const { data, error } = useApi<any>(`/api/v1/networks?period=${period}`);
  const live = useApi<any>("/api/v1/live?hours=72");
  const nets = (data?.networks ?? []).filter((n: any) => n.network !== "bank_rail");
  const rail = (data?.networks ?? []).find((n: any) => n.network === "bank_rail");
  const byNet = (key: string) => {
    const m: Record<string, any[]> = {};
    for (const r of live.data?.[key] ?? []) (m[r.network] ??= []).push(r);
    return m;
  };
  const appr = byNet("by_network"), lat = byNet("latency");
  const order = ["visa", "mastercard", "amex", "discover"];
  return (
    <>
      <PageHead title="Payment Networks"
        sub="Card networks (Visa and Mastercard primary, Amex and Discover secondary) are shown separately from processors, sponsor banks and merchant clients."
        right={<Seg value={period} options={[["24h", "24h"], ["7d", "7 days"], ["30d", "30 days"]] as any} onChange={setPeriod} label="Period" />} />
      <Err e={error} />
      <div className="grid g4">
        {!data ? Array.from({ length: 4 }).map((_, i) => <Loading key={i} h={180} />) : order.map((id) => nets.find((n: any) => n.network === id)).filter(Boolean).map((n: any) => (
          <section key={n.network} className="card stack" style={{ gap: 8 }}>
            <div className="row"><i style={{ width: 10, height: 10, borderRadius: 3, background: `var(--s${NETWORK_SLOT[n.network]})`, display: "inline-block" }} />
              <h2 style={{ flex: 1 }}>{n.name}</h2><span className="chip">{n.network === "visa" || n.network === "mastercard" ? "primary" : "secondary"}</span></div>
            <div className="row"><span style={{ fontSize: 24, fontWeight: 600 }}>{pct(n.approval_rate)}</span><Status s={n.approval_status} /></div>
            <div className="small faint">approval · baseline {pct(n.baseline_approval_rate)} · target {pct(n.approval_target)}</div>
            <table className="t small"><tbody>
              <tr><td className="faint">Share of volume</td><td className="n">{pct(n.share_of_txns)}</td></tr>
              <tr><td className="faint">Transactions</td><td className="n">{num(n.txns)}</td></tr>
              <tr><td className="faint">Approved value</td><td className="n">{money(n.approved_minor)}</td></tr>
              <tr><td className="faint">p95 network latency</td><td className="n">{ms(n.p95_latency_ms)}</td></tr>
              <tr><td className="faint">Availability</td><td className="n">{pct(n.availability, 2)}</td></tr>
              <tr><td className="faint">Fraud rate</td><td className="n">{bps(n.fraud_rate_bps)}</td></tr>
              <tr><td className="faint">Chargebacks / 10k</td><td className="n">{bps(n.chargeback_rate_bps)}</td></tr>
              <tr><td className="faint">Cost per txn</td><td className="n">{money(n.cost_per_txn_minor)}</td></tr>
              <tr><td className="faint">Net margin</td><td className="n">{pct(n.net_margin_rate)}</td></tr>
            </tbody></table>
          </section>
        ))}
      </div>
      <div className="sp" />
      <div className="grid g2">
        <Card title="Approval rate by network, hourly" sub="Last 72 hours of landed data">
          {live.data ? <LineChart fmt={(v) => pct(v, 0)} xFmt={(t) => t.slice(5, 13).replace("T", " ") + "h"} yMax={1}
            series={order.filter((k) => appr[k]).map((k) => ({ key: k, name: NETWORK_NAME[k], slot: NETWORK_SLOT[k],
              points: appr[k].map((r) => ({ t: r.hour, v: r.txns >= 3 ? r.approval_rate : null })) }))} /> : <Loading h={220} />}
        </Card>
        <Card title="p95 network latency, hourly" sub="Excludes processor-side 96 failures, so a processor outage does not read as a network problem">
          {live.data ? <LineChart fmt={(v) => `${Math.round(v)} ms`} xFmt={(t) => t.slice(5, 13).replace("T", " ") + "h"}
            series={order.filter((k) => lat[k]).map((k) => ({ key: k, name: NETWORK_NAME[k], slot: NETWORK_SLOT[k],
              points: lat[k].map((r) => ({ t: r.hour, v: r.p95 })) }))} /> : <Loading h={220} />}
        </Card>
      </div>
      <div className="sp" />
      <Card title="Card category split" sub="Approval rate and approved value by network and card category">
        <div className="scroll"><table className="t">
          <thead><tr><th>Network</th>{CATS.map((c) => <th key={c} className="n">{c}</th>)}</tr></thead>
          <tbody>{nets.map((n: any) => (
            <tr key={n.network}><td>{n.name}</td>{CATS.map((c) => { const x = n.categories?.[c];
              return <td key={c} className="n">{x ? <>{pct(x.approval_rate)} <span className="faint small">· {num(x.txns)} · {money(x.approved_minor)}</span></> : <span className="faint">–</span>}</td>; })}</tr>))}</tbody>
        </table></div>
        {rail && <div className="small faint" style={{ marginTop: 8 }}>Bank rail (account-to-account, not a card network): {num(rail.txns)} transactions, {pct(rail.approval_rate)} approval.</div>}
      </Card>
      <div className="sp" />
      <Card title="Network status events" sub="Synthetic operational notices (maintenance, degradation)">
        {!data?.status_events?.length ? <div className="muted small">No network status events in this window.</div> : (
          <table className="t"><thead><tr><th>Event</th><th>Network</th><th>Status</th><th>Window</th><th>Note</th></tr></thead>
            <tbody>{data.status_events.map((e: any) => <tr key={e.status_event_id}><td className="mono">{e.status_event_id}</td><td>{NETWORK_NAME[e.network_id] ?? e.network_id}</td>
              <td>{e.status}</td><td className="small">{when(e.start_ts)} → {when(e.end_ts)}</td><td className="small">{e.summary}</td></tr>)}</tbody></table>
        )}
      </Card>
      <Evidence ids={data?.evidence} />
    </>
  );
}
