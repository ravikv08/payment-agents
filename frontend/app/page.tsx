"use client";
import Link from "next/link";
import { useEffect, useState } from "react";
import { NO_ALERTS, useApi } from "@/lib/api";
import { money, pct, when } from "@/lib/format";
import { Card, Err, Evidence, Kpi, Loading, PageHead, Seg, Sev } from "@/components/ui";
import { HealthRing, LineChart } from "@/components/charts";
import { AgentRun, RunRequest } from "@/components/AgentRun";

const PERIODS = [["24h", "Last 24h"], ["7d", "7 days"], ["30d", "30 days"]] as [string, string][];

export default function Overview() {
  const [period, setPeriod] = useState("24h");
  const [poll, setPoll] = useState(0);
  const brief = useApi<any>("/api/v1/briefing", poll);
  const ov = useApi<any>(`/api/v1/overview?period=${period}`);
  const trend = useApi<any>("/api/v1/trend?metric=approval_rate&days=30");
  const [run, setRun] = useState<RunRequest | null>(null);
  const b = brief.data;
  useEffect(() => { setPoll(b?.alerts_state === "checking" ? 3000 : 0); }, [b?.alerts_state]);
  const target = ov.data?.kpis?.find((k: any) => k.key === "approval_rate")?.target?.target_value;

  return (
    <>
      <PageHead title="Executive Overview"
        sub="Is the business healthy right now, what needs attention, and what should leadership do about it?"
        right={<Seg value={period} options={PERIODS} onChange={setPeriod} label="Period" />} />

      <Card>
        {!b ? <Loading h={120} /> : (
          <div className="hero">
            <HealthRing score={period === "24h" ? b.health_score : ov.data?.health_score ?? b.health_score}
              state={period === "24h" ? b.health_state : "period view"} />
            <div className="stack" style={{ gap: 8 }}>
              <div className="small faint">Daily briefing · as of {when(b.as_of)} · generated from governed metrics (template wording, no free-form model text)</div>
              <h2>{b.headline}</h2>
              <div className="row small muted">
                <span>{b.top_risks.length} top risks</span>·<span>{money(b.estimated_impact_minor)} estimated impact from active alerts</span>
                ·<span>Health = {period === "24h" ? b.health_formula : ov.data?.health_formula}</span>
              </div>
            </div>
          </div>
        )}
        <Err e={brief.error} />
      </Card>
      <div className="sp" />

      {ov.error && <Err e={ov.error} />}
      <div className="kpis">
        {ov.data ? ov.data.kpis.map((k: any) => <Kpi key={k.key} k={k} />) : Array.from({ length: 8 }).map((_, i) => <Loading key={i} />)}
      </div>
      <div className="small faint" style={{ marginTop: 6 }}>
        Baseline = average of the previous {ov.data?.baseline_windows ?? "–"} windows of the same length. Targets are demo targets, not commitments.
      </div>
      <div className="sp" />

      <div className="grid g2">
        <Card title="Top risks" sub="Ranked by estimated business impact" right={<Link className="btn sm" href="/alerts/">All alerts</Link>}>
          {!b ? <Loading /> : b.top_risks.length === 0 ? <div className="muted">{NO_ALERTS[b.alerts_state] ?? "No open risks."}</div> : (
            <div className="list">
              {b.top_risks.map((r: any) => (
                <Link key={r.alert_id} href={`/alerts/?id=${encodeURIComponent(r.alert_id)}`} className="item">
                  <span className={`sevbar ${r.severity}`} />
                  <div className="grow"><div>{r.text}</div>
                    <div className="small faint">{r.owner} · {money(r.impact_minor)} impact · {r.active ? "active now" : "recent"}</div></div>
                  <Sev s={r.severity} />
                </Link>
              ))}
            </div>
          )}
        </Card>
        <Card title="What improved" sub="Versus the same-length baseline">
          {!b ? <Loading /> : b.positives.length === 0 ? <div className="muted">No material improvements in the last 24 hours.</div> : (
            <div className="list">{b.positives.map((p: any) => (
              <div key={p.kpi} className="item"><span className="st st-ok" aria-hidden>↑</span><div className="grow">{p.text}</div>
                <span className="small delta-good">+{(100 * p.improvement).toFixed(1)}%</span></div>))}</div>
          )}
        </Card>
      </div>
      <div className="sp" />

      <div className="grid g2">
        <Card title="Approval rate, 30 days" sub="Daily, all networks · dashed line is the demo target">
          {trend.data ? <LineChart height={200} fmt={(v) => pct(v)} refLine={target} refLabel={target ? `target ${pct(target)}` : undefined}
            series={[{ key: "a", name: "Approval rate", slot: 1, points: trend.data.series.map((p: any) => ({ t: p.t, v: p.value })) }]} /> : <Loading h={200} />}
        </Card>
        <Card title="Leadership actions" sub="Recommendations only: every action needs a human decision">
          {!b ? <Loading /> : (
            <div className="list">{b.leadership_actions.map((a: any, i: number) => (
              <div key={i} className="item"><span className="faint small" style={{ width: 16 }}>{i + 1}</span>
                <div className="grow">{a.action}<div className="small faint">Owner: {a.owner}</div></div></div>))}</div>
          )}
        </Card>
      </div>
      <div className="sp" />

      <Card title="Ask a follow-up" sub="Each question runs a real agent pattern over the governed tools">
        <div className="row">
          {b?.follow_ups?.map((f: any) => (
            <button key={f.label} className="btn" onClick={() => setRun({ question: f.question, pattern: f.pattern, alert_id: f.alert_id })}>{f.label}</button>
          ))}
        </div>
        {run && <><div className="sp" /><AgentRun req={run} /></>}
      </Card>
      <Evidence ids={ov.data?.evidence} />
    </>
  );
}
