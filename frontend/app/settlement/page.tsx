"use client";
import { useState } from "react";
import { useApi } from "@/lib/api";
import { money, num, pct } from "@/lib/format";
import { Card, Err, Evidence, Kpi, Loading, PageHead, Seg } from "@/components/ui";
import { HBars } from "@/components/charts";

const RAIL: Record<string, string> = { visa_direct: "Visa Direct", mastercard_send: "Mastercard Send", amex_net: "Amex network",
  discover_net: "Discover network", rtp: "RTP", ach: "ACH", fednow: "FedNow" };

export default function Settlement() {
  const [period, setPeriod] = useState("7d");
  const { data, error } = useApi<any>(`/api/v1/settlement?period=${period}`);
  const t = data?.total;
  return (
    <>
      <PageHead title="Settlement & Reconciliation" sub="Are merchant clients funded on time and in full? Breaks are expected minus settled amounts; agents never move money."
        right={<Seg value={period} options={[["24h", "24h"], ["7d", "7 days"], ["30d", "30 days"]] as any} onChange={setPeriod} label="Period" />} />
      <Err e={error} />
      {!t ? <Loading h={120} /> : (
        <div className="kpis four">
          <Kpi k={{ key: "b", label: "Settlement batches", unit: "count", value: t.batches, baseline: null, status: "ok" }} />
          <Kpi k={{ key: "o", label: "Funded on time", unit: "ratio", value: t.on_time_rate, baseline: null, status: t.on_time_rate < 0.97 ? "breach" : "ok",
            target: { direction: "min", target_value: 0.97 } }} />
          <Kpi k={{ key: "recon_breaks", label: "Reconciliation breaks", unit: "minor", value: t.break_minor, baseline: null, status: t.break_minor > 0 ? "breach" : "ok" }} />
          <Kpi k={{ key: "e", label: "Expected funding", unit: "minor", value: t.expected_minor, baseline: null, status: "ok" }} />
        </div>
      )}
      <div className="sp" />
      <div className="grid g2">
        <Card title="On-time rate by rail" sub="Share of batches funded within the rail's service level">
          {data && <HBars rows={data.by_rail.map((r: any) => ({ label: RAIL[r.rail] ?? r.rail, value: r.on_time_rate, note: `${num(r.late_batches)} late of ${num(r.batches)}` }))} fmt={(v) => pct(v)} />}
        </Card>
        <Card title="By sponsor bank" sub="Fictional sponsor banks">
          {data && <div className="scroll"><table className="t"><thead><tr><th>Sponsor bank</th><th className="n">Batches</th><th className="n">On time</th><th className="n">Breaks</th></tr></thead>
            <tbody>{data.by_sponsor_bank.map((b: any) => <tr key={b.sponsor_bank_id}><td>{b.name}</td><td className="n">{num(b.batches)}</td>
              <td className="n">{pct(b.on_time_rate)}</td><td className="n">{money(b.break_minor)}</td></tr>)}</tbody></table></div>}
        </Card>
      </div>
      <div className="sp" />
      <Card title="Exceptions" sub="Short settlements (breaks) first, then the latest-funded batches">
        {data && (data.exceptions.length === 0 ? <div className="muted">No exceptions.</div> :
          <div className="scroll"><table className="t"><thead><tr><th>Date</th><th>Merchant</th><th>Rail</th><th className="n">Expected</th><th className="n">Settled</th>
            <th className="n">Break</th><th className="n">Delay</th><th>Status</th></tr></thead>
            <tbody>{data.exceptions.map((e: any, i: number) => <tr key={i}><td>{e.settlement_date}</td><td>{e.merchant_name}</td><td>{RAIL[e.rail] ?? e.rail}</td>
              <td className="n">{money(e.expected_minor, false)}</td><td className="n">{money(e.settled_minor, false)}</td>
              <td className="n">{e.break_minor ? <b className="delta-bad">{money(e.break_minor, false)}</b> : "–"}</td>
              <td className="n">{e.delay_hours != null ? `${e.delay_hours} h` : "–"}</td><td><span className="chip">{(e.recon_status[0].toUpperCase() + e.recon_status.slice(1)).replace(/_/g, " ")}</span></td></tr>)}</tbody></table></div>)}
      </Card>
      <Evidence ids={data?.evidence} />
    </>
  );
}
