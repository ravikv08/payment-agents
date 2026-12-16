"use client";
import { useContext, useState } from "react";
import { postJSON, useApi } from "@/lib/api";
import { NETWORK_NAME, NETWORK_SLOT, PROCESSOR_SLOT, pct, when } from "@/lib/format";
import { Card, Err, Loading, PageHead, Seg } from "@/components/ui";
import { LineChart } from "@/components/charts";
import { LiveContext } from "@/components/LiveProvider";

const SCEN: [string, string, string][] = [
  ["processor_outage", "Processor outage", "PRC03"], ["network_outage", "Card network outage", "mastercard"],
  ["fraud_spike", "Card-testing fraud spike", ""], ["merchant_incident", "Merchant integration incident", ""],
  ["settlement_discrepancy", "Settlement discrepancy", ""]];

function Controls() {
  const { system } = useContext(LiveContext);
  const st = useApi<any>("/api/v1/live/state", 3000);
  const [type, setType] = useState("processor_outage");
  const [target, setTarget] = useState("");
  const [hours, setHours] = useState("3");
  const [err, setErr] = useState<string | null>(null);
  const call = async (path: string, body: any = {}) => {
    setErr(null);
    try { await postJSON(path, body); st.reload(); } catch (e: any) { setErr(e.message); }
  };
  if (system && system.mode !== "live-simulated") {
    return (
      <div className="banner">
        Batch mode: this view shows the last 24 hours of the static dataset. To watch simulated batches land every few seconds and inject incidents,
        restart the backend with <code>make live</code> (sets <code>FINAGENT_LIVE=1</code>). The simulator writes to a private copy of the database, never the base dataset.
      </div>
    );
  }
  const s = st.data;
  return (
    <Card title="Simulator" sub="Synthetic ingestion: each tick lands a batch in bronze → silver → gold, then the persistent monitor evaluates it"
      right={s && <div className="row">
        {s.running ? <button className="btn" onClick={() => call("/api/v1/live/pause")}>Pause</button>
          : <button className="btn primary" onClick={() => call("/api/v1/live/start")}>Start</button>}
        <button className="btn" disabled={s.running} onClick={() => call("/api/v1/live/tick")}>Step one batch</button>
      </div>}>
      {!s ? <Loading h={60} /> : (
        <div className="stack" style={{ gap: 10 }}>
          <div className="row small">
            <span className={"chip " + (s.running ? "live" : "")}><span className={"dot " + (s.running ? "pulse" : "")} />{s.running ? "running" : "paused"}</span>
            <span className="chip">Simulated time {when(s.sim_now)}</span>
            <span className="chip">{s.step_minutes} min per batch, every {s.interval_s}s</span>
            <span className="chip">{s.ticks} batches · {s.txns_ingested?.toLocaleString()} transactions ingested</span>
          </div>
          <div className="row">
            <select value={type} onChange={(e) => { setType(e.target.value); setTarget(""); }} aria-label="Scenario">
              {SCEN.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select>
            <input type="text" placeholder={`target (default ${SCEN.find((x) => x[0] === type)?.[2] || "a top-10 client"})`} value={target}
              onChange={(e) => setTarget(e.target.value)} style={{ width: 230 }} aria-label="Target" />
            <select value={hours} onChange={(e) => setHours(e.target.value)} aria-label="Duration">
              {["1", "3", "6", "12"].map((h) => <option key={h} value={h}>{h} sim hours</option>)}</select>
            <button className="btn primary" onClick={() => call("/api/v1/live/scenario", { type, target: target || null, hours: Number(hours) })}>Inject incident</button>
          </div>
          {err && <div className="err">{err}</div>}
          {s.scenarios?.length > 0 && (
            <table className="t small"><thead><tr><th>Scenario</th><th>Target</th><th>Window (sim time)</th><th>Effect</th><th>State</th></tr></thead>
              <tbody>{s.scenarios.map((x: any) => <tr key={x.id}><td>{x.label}</td><td className="mono">{x.target}</td>
                <td>{when(x.start)} → {when(x.end)}</td><td className="muted">{x.effect}</td>
                <td>{x.active ? <span className="chip live"><span className="dot pulse" />active</span> : <span className="chip">ended</span>}</td></tr>)}</tbody></table>
          )}
        </div>
      )}
    </Card>
  );
}

export default function Live() {
  const [hours, setHours] = useState("24");
  const { data, error } = useApi<any>(`/api/v1/live?hours=${hours}`);
  const { events } = useContext(LiveContext);
  const group = (rows: any[], key: string) => rows.reduce((m: any, r: any) => ((m[r[key]] ??= []).push(r), m), {});
  const byP = data ? group(data.by_processor, "processor_id") : {}, byN = data ? group(data.by_network, "network") : {};
  const xf = (t: string) => t.slice(11, 13) + "h";
  return (
    <>
      <PageHead title="Live Payment Health" sub="Hour-by-hour approval health by processor and network, with the stream of landed batches."
        right={<Seg value={hours} options={[["6", "6h"], ["24", "24h"], ["72", "72h"]] as any} onChange={setHours} label="Window" />} />
      <Controls />
      <div className="sp" />
      <Err e={error} />
      <div className="grid g2">
        <Card title="Approval by processor" sub="Hourly · hours with fewer than 3 transactions are left blank">
          {data ? <LineChart xFmt={xf} fmt={(v) => pct(v, 0)} yMax={1} series={Object.keys(byP).sort().map((p) => ({ key: p, slot: PROCESSOR_SLOT[p] ?? 6,
            name: data.processor_names?.[p]?.replace("Processor ", "") ?? p, points: byP[p].map((r: any) => ({ t: r.hour, v: r.txns >= 3 ? r.approval_rate : null })) }))} /> : <Loading h={220} />}
        </Card>
        <Card title="Approval by card network" sub="Hourly">
          {data ? <LineChart xFmt={xf} fmt={(v) => pct(v, 0)} yMax={1} series={["visa", "mastercard", "amex", "discover"].filter((n) => byN[n]).map((n) => ({ key: n,
            slot: NETWORK_SLOT[n], name: NETWORK_NAME[n], points: byN[n].map((r: any) => ({ t: r.hour, v: r.txns >= 3 ? r.approval_rate : null })) }))} /> : <Loading h={220} />}
        </Card>
      </div>
      <div className="sp" />
      <Card title="Ingestion feed" sub="Each batch: window, rows, approval, active scenarios and any alerts the monitor raised">
        {events.length === 0 ? <div className="muted small">No batches received in this session yet.</div> : (
          <div className="feed">{events.map((e: any, i: number) => (
            <div key={i} className="ev"><span className="mono faint">{e.window?.[1]?.slice(5, 16).replace("T", " ")}</span>
              <span>{e.txns} txns · approval {pct(e.approval_rate)} · {e.write_ms} ms
                {e.active_scenarios?.length > 0 && <span className="faint"> · scenario {e.active_scenarios.join(", ")}</span>}
                {e.new_alerts?.length > 0 && <b className="delta-bad"> · {e.new_alerts.length} new alert(s): {e.new_alerts.map((a: any) => a.rule.replace(/_/g, " ") + " " + a.entity).join(", ")}</b>}
              </span></div>))}</div>
        )}
      </Card>
    </>
  );
}
