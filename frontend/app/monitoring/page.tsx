"use client";
import { postJSON, useApi } from "@/lib/api";
import { when } from "@/lib/format";
import { Card, Err, Loading, PageHead } from "@/components/ui";

export default function Monitoring() {
  const { data, error, reload } = useApi<any>("/api/v1/monitor", 10000);
  const s = data?.state;
  const toggle = async () => { await postJSON(`/api/v1/monitor/${s?.paused ? "resume" : "pause"}`, {}); reload(); };
  const alerts = [...(data?.alerts ?? [])].sort((a, b) => (a.first_window < b.first_window ? 1 : -1));
  return (
    <>
      <PageHead title="Persistent Monitoring"
        sub="An always-on agent that evaluates every landed hour against deterministic rules, de-duplicates incidents into one alert per episode, and survives restarts (its cursor is checkpointed after alerts are durable)."
        right={s && <button className="btn" onClick={toggle}>{s.paused ? "Resume monitor" : "Pause monitor"}</button>} />
      <Err e={error} />
      {!data ? <Loading h={200} /> : (
        <>
          <div className="grid g4">
            <div className="card kpi"><div className="label">State</div><div className="value" style={{ fontSize: 18 }}>
              <span className={"dot " + (s.paused ? "" : "pulse")} /> {s.paused ? "Paused" : data.ready ? "Watching" : "Catching up"}</div></div>
            <div className="card kpi"><div className="label">Evaluated up to</div><div className="value" style={{ fontSize: 18 }}>{when(s.cursor)}</div></div>
            <div className="card kpi"><div className="label">Windows evaluated</div><div className="value">{s.ticks?.toLocaleString()}</div></div>
            <div className="card kpi"><div className="label">Alerts raised</div><div className="value">{s.alerts_raised}</div></div>
          </div>
          {data.error && <div className="err">{data.error}</div>}
          <div className="sp" />
          <div className="grid g2">
            <Card title="Hourly rules" sub="Each needs minimum volume, a threshold, and a binomial z-score vs the baseline (suppresses low-volume noise)">
              <div className="list">{data.hourly_rules.map((r: any) => <div key={r.id} className="item small"><code>{r.id}</code><div className="grow muted">{r.description}
                <div className="faint">min n {r.min_n} · z ≥ {r.min_z}</div></div></div>)}</div>
            </Card>
            <Card title="Daily business rules" sub="Evaluated when a day completes, via the monitor-only business_signals tool">
              <div className="list">{data.daily_rules.map((r: any) => <div key={r.id} className="item small"><code>{r.id}</code><div className="grow muted">{r.description}</div></div>)}</div>
            </Card>
          </div>
          <div className="sp" />
          <Card title="Alert timeline" sub="One row per de-duplicated episode">
            <div className="scroll"><table className="t small"><thead><tr><th>First window</th><th>Rule</th><th>Entity</th><th className="n">Windows</th><th>Status</th><th>Investigation</th></tr></thead>
              <tbody>{alerts.map((a: any) => <tr key={a.dedup_key}><td>{when(a.first_window)}</td><td><code>{a.rule}</code></td><td>{a.entity}</td>
                <td className="n">{a.occurrences}</td><td><span className="chip">{a.status === "open" ? "new" : a.status}</span></td>
                <td className="mono faint">{a.investigation_run_id ?? "–"}</td></tr>)}</tbody></table></div>
          </Card>
        </>
      )}
    </>
  );
}
