"use client";
import { Suspense, useContext, useEffect, useState } from "react";
import { useSearchParams } from "next/navigation";
import { NO_ALERTS, getJSON, postJSON, useApi } from "@/lib/api";
import { money, num, when } from "@/lib/format";
import { LiveContext } from "@/components/LiveProvider";
import { Icon } from "@/components/icons";
import { Card, Err, Fact, Loading, PageHead, Seg, Sev } from "@/components/ui";
import { AgentRun, RunRequest } from "@/components/AgentRun";

const STATUS_NEXT: Record<string, [string, string][]> = {
  new: [["investigating", "Start investigating"], ["resolved", "Resolve"]],
  investigating: [["mitigated", "Mark mitigated"], ["resolved", "Resolve"]],
  mitigated: [["resolved", "Resolve"], ["investigating", "Reopen"]],
  resolved: [["investigating", "Reopen"]],
};

function AlertDetail({ a, onChange }: { a: any; onChange: () => void }) {
  const [run, setRun] = useState<RunRequest | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const demo = useContext(LiveContext).system?.demo;
  const setStatus = async (s: string) => {
    setBusy(true); setErr(null);
    try { await postJSON(`/api/v1/alerts/${encodeURIComponent(a.id)}/status`, { status: s }); onChange(); }
    catch (e: any) { setErr(e.message); } finally { setBusy(false); }
  };
  const launch = async (mode: string) => {
    const r = await getJSON(`/api/v1/alerts/${encodeURIComponent(a.id)}/investigation?mode=${mode}`);
    if (a.status === "new" && !demo) await postJSON(`/api/v1/alerts/${encodeURIComponent(a.id)}/status`, { status: "investigating", note: "investigation launched" }).catch(() => null);
    setRun({ question: r.question, pattern: r.pattern, alert_id: a.id });
  };
  const imp = a.impact;
  return (
    <div className="stack alert-body" style={{ gap: 24 }}>
      <div className="grid g3">
        <div><h3>What happened</h3><div>{a.description}</div>
          <div className="small faint">{when(a.started)} to {when(a.last_seen)}, {a.windows} monitor window{a.windows === 1 ? "" : "s"}</div></div>
        <div><h3>Estimated impact</h3><div className="figure">{money(imp.impact_minor)}</div>
          <div className="small faint">{imp.impact_basis}{imp.customers_affected != null && `, ${num(imp.customers_affected)} customers affected`}</div>
          {imp.funds_delayed_minor != null && <div className="small">Funds delayed: <b>{money(imp.funds_delayed_minor)}</b></div>}</div>
        <div><h3>Owner and action</h3><div>{a.owner_team}</div><div className="small">{a.recommended_action}</div>
          <div className="small faint">Recommendation only. A person approves and executes it.</div></div>
      </div>
      <div>
        <h3>Root cause <span className={`conf ${a.root_cause.status === "supported" || a.root_cause.status === "corroborated" ? "corroborated" : "hypothesis"}`}>{a.root_cause.status}</span></h3>
        <div>{a.root_cause.text}</div>
        {a.root_cause.evidence?.length > 0 && <div className="ids">{a.root_cause.evidence.slice(0, 8).map((q: string) => <span key={q}>{q}</span>)}</div>}
      </div>
      {imp.affected_merchants?.length > 0 && (
        <div className="scroll"><h3 style={{ marginBottom: 10 }}>Affected merchants</h3>
          <table className="t small"><thead><tr><th>Merchant</th>{Object.keys(imp.affected_merchants[0]).filter((k) => !["merchant_id", "merchant_name"].includes(k)).map((k) => <th key={k} className="n">{(k[0].toUpperCase() + k.slice(1)).replace(/_minor$/, "").replace(/_/g, " ")}</th>)}</tr></thead>
            <tbody>{imp.affected_merchants.slice(0, 8).map((m: any) => (
              <tr key={m.merchant_id}><td>{m.merchant_name} <span className="faint small">{m.merchant_id}</span></td>
                {Object.entries(m).filter(([k]) => !["merchant_id", "merchant_name"].includes(k)).map(([k, v]) => <td key={k} className="n">{k.endsWith("minor") ? money(v as number) : num(v as number)}</td>)}</tr>))}</tbody></table>
        </div>
      )}
      <div className="row">
        <span className="small faint">{demo ? "Status changes are off in the public demo" : "Move to"}</span>
        {!demo && STATUS_NEXT[a.status]?.map(([s, l]) => <button key={s} className="btn sm" disabled={busy} onClick={() => setStatus(s)}>{l}</button>)}
        <span style={{ flex: 1 }} />
        <span className="small faint">Investigate with</span>
        <button className="btn sm primary" onClick={() => launch("recursive")}>Recursive investigator</button>
        <button className="btn sm" onClick={() => launch("multi")}>Multi-agent team</button>
      </div>
      {err && <div className="err">{err}</div>}
      {run && <Card title="Investigation"><AgentRun req={run} onDone={() => onChange()} /></Card>}
    </div>
  );
}

function Alerts() {
  const sp = useSearchParams();
  const focus = sp.get("id");
  const [show, setShow] = useState<"open" | "all">("open");
  const [sev, setSev] = useState("all");
  const { data, error, reload } = useApi<any>(`/api/v1/alerts?include_resolved=${show === "all"}`, 10000);
  const [open, setOpen] = useState<string | null>(focus);
  useEffect(() => { if (focus) setOpen(focus); }, [focus]);
  const list = (data?.alerts ?? []).filter((a: any) => sev === "all" || a.severity === sev);
  return (
    <>
      <PageHead title="Alerts & Incidents"
        sub="Raised by the persistent monitor from deterministic rules, then sized by business impact. Highest priority first: active, then estimated impact × severity."
        right={<div className="row"><Seg value={sev} options={["all", "critical", "high", "medium", "low"]} onChange={setSev} label="Severity" />
          <Seg value={show} options={[["open", "Open"], ["all", "Include resolved"]] as any} onChange={setShow as any} label="Status" /></div>} />
      {data && (
        <div className="kpis four" style={{ marginBottom: 28 }}>
          {(["critical", "high", "medium", "low"] as const).map((s) => (
            <Fact key={s} label={<Sev s={s} />}>{data.counts[s]}</Fact>))}
        </div>
      )}
      <Err e={error} />
      {!data ? <Loading h={300} /> : list.length === 0 ? <div className="banner">{NO_ALERTS[data.alerts_state] ?? "No alerts match."}</div> : (
        <div>
          {list.map((a: any) => (
            <section key={a.id} className="alert" id={a.id}>
              <button type="button" className="alert-row" aria-expanded={open === a.id} onClick={() => setOpen(open === a.id ? null : a.id)}>
                <span className="sevcol"><Sev s={a.severity} /></span>
                <span className="grow" style={{ flex: 1, minWidth: 0 }}>
                  <span className="title">{a.headline}</span>
                  <span className="facts">
                    <span>{a.impact.funds_delayed_minor != null ? `${money(a.impact.funds_delayed_minor)} delayed` : `${money(a.impact.impact_minor)} impact`}</span>
                    {a.impact.customers_affected != null && <span>{num(a.impact.customers_affected)} customers</span>}
                    <span>{a.entity_type[0].toUpperCase() + a.entity_type.slice(1)}: {a.entity_name}</span><span>{a.owner_team}</span><span>Since {when(a.started)}</span>
                  </span>
                </span>
                {a.active && <span className="chip live"><span className="dot pulse" />Active</span>}
                <span className="chip">{a.status[0].toUpperCase() + a.status.slice(1)}</span>
                <span className="chev"><Icon name="chevron" /></span>
              </button>
              {open === a.id && <AlertDetail a={a} onChange={reload} />}
            </section>
          ))}
        </div>
      )}
      {data && <div className="note">Severity bands: {data.severity_bands}. Impact for decline incidents = approvals lost versus the entity&apos;s own 7-day rate × average ticket × take rate.</div>}
    </>
  );
}

export default function Page() {
  return <Suspense fallback={<Loading h={300} />}><Alerts /></Suspense>;
}
