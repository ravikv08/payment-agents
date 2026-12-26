"use client";
import { useContext } from "react";
import { LiveContext } from "@/components/LiveProvider";
import { postJSON, useApi } from "@/lib/api";
import { when } from "@/lib/format";
import { Card, Err, Fact, Loading, PageHead } from "@/components/ui";

export default function Monitoring() {
  const { data, error, reload } = useApi<any>("/api/v1/monitor", 10000);
  const { system } = useContext(LiveContext);
  const s = data?.state;
  const toggle = async () => { await postJSON(`/api/v1/monitor/${s?.paused ? "resume" : "pause"}`, {}); reload(); };
  const alerts = [...(data?.alerts ?? [])].sort((a, b) => (a.first_window < b.first_window ? 1 : -1));
  return (
    <>
      <PageHead title="Persistent Monitoring"
        sub="An always-on agent that checks every hour against fixed rules, raises one alert per incident and picks up where it left off after a restart."
        right={s && system?.operator && <button className="btn" onClick={toggle}>{s.paused ? "Resume monitor" : "Pause monitor"}</button>} />
      <Err e={error} />
      {!data ? <Loading h={200} /> : (
        <>
          <div className="kpis four">
            <Fact label="State" text><span className={"dot " + (s.paused ? "" : "pulse")} style={{ marginRight: 8, verticalAlign: 2 }} />{s.paused ? "Paused" : data.ready ? "Watching" : "Catching up"}</Fact>
            <Fact label="Evaluated up to" text>{when(s.cursor)}</Fact>
            <Fact label="Windows evaluated">{s.ticks?.toLocaleString()}</Fact>
            <Fact label="Alerts raised">{s.alerts_raised}</Fact>
          </div>
          {data.error && <div className="err">{data.error}</div>}
          <div className="sp" />
          <div className="grid g2">
            <Card title="Hourly rules" sub="Each needs minimum volume, a threshold, and a binomial z-score vs the baseline (suppresses low-volume noise)">
              <div className="list">{data.hourly_rules.map((r: any) => <div key={r.id} className="item"><div className="grow"><code>{r.id}</code><div className="muted">{r.description}</div>
                <div className="small faint">At least {r.min_n} transactions, z ≥ {r.min_z}</div></div></div>)}</div>
            </Card>
            <Card title="Daily business rules" sub="Evaluated when a day completes, via the monitor-only business_signals tool">
              <div className="list">{data.daily_rules.map((r: any) => <div key={r.id} className="item"><div className="grow"><code>{r.id}</code><div className="muted">{r.description}</div></div></div>)}</div>
            </Card>
          </div>
          <div className="sp" />
          <Card title="Alert timeline" sub="One row per de-duplicated episode">
            <div className="scroll"><table className="t"><thead><tr><th>First window</th><th>Rule</th><th>Entity</th><th className="n">Windows</th><th>Status</th><th>Investigation</th></tr></thead>
              <tbody>{alerts.map((a: any) => <tr key={a.dedup_key}><td>{when(a.first_window)}</td><td><code>{a.rule}</code></td><td>{a.entity}</td>
                <td className="n">{a.occurrences}</td><td><span className="chip">{a.status === "open" ? "New" : a.status[0].toUpperCase() + a.status.slice(1)}</span></td>
                <td className="mono faint">{a.investigation_run_id ?? "–"}</td></tr>)}</tbody></table></div>
          </Card>
        </>
      )}
    </>
  );
}
