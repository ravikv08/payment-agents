"use client";
import Link from "next/link";
import { useContext } from "react";
import { LiveContext } from "@/components/LiveProvider";
import { Runtime, ThemeToggle } from "@/components/Shell";
import { Icon, IconName, Mark } from "@/components/icons";

const ask = (question: string, pattern: string) => `/studio/?pattern=${pattern}&ask=${encodeURIComponent(question)}`;
const OUTAGE = "Why did the approval rate drop on 2026-12-14?";

// Every figure below is what the investigator answers to OUTAGE on the bundled dataset (tests/test_front_page.py runs it).
const STEPS: [string, string, boolean][] = [
  ["Confirmed the drop", "Approvals fell to 84.15%, from 95.40% on the other days", true],
  ["Tested the processor", "PRC02 explains 96% of the drop", true],
  ["Set issuer and wallet aside", "The top issuer explains 22%, the top wallet 6%", false],
  ["Read the error codes", "Code 96, system malfunction: 36.12% of attempts", true],
  ["Matched an incident", "INC-2041 on PRC02, from 10:12 to 16:04 UTC", true],
];
const SPLITS: [string, string, string, number][] = [
  ["Processor", "PRC02", "Supported", 96], ["Product", "push_to_card", "Inconclusive", 61], ["Issuer", "ISS03", "Rejected", 22], ["Wallet", "apple_pay", "Rejected", 6]];
const PATTERNS: [IconName, string, string][] = [
  ["orchestrator", "Multi-agent orchestrator", "Ten specialists, called only when needed"], ["single", "Single agent", "Quick answers about transactions"],
  ["investigator", "Recursive investigator", "Tests causes until one holds"], ["monitor", "Persistent monitor", "Checks every hour and raises alerts"]];
const TRIES: [string, string, string][] = [
  [OUTAGE, "investigator", "Investigate"], ["How is fraud performing?", "orchestrator", "Ask the specialists"],
  ["Full business health report for the last 30 days", "orchestrator", "Run the full report"]];

function Field({ icon, title, children }: { icon: IconName; title: string; children: React.ReactNode }) {
  return <div><span className="tile"><Icon name={icon} size={18} /></span><b>{title}</b>{children}</div>;
}

export default function Front() {
  const { system } = useContext(LiveContext);
  return (
    <div className="front">
      <header className="bar"><div className="col">
        <Link href="/" className="brand"><Mark />FinAgent</Link>
        <Link href="/overview/" className="nav-l">Overview</Link>
        <Link href="/alerts/" className="nav-l">Alerts</Link>
        <Link href="/governance/" className="nav-l">Governance</Link>
        <span className="grow" />
        <span className="theme"><ThemeToggle /></span>
        <Link href="/studio/" className="btn primary">Open Agent Studio</Link>
      </div></header>

      <main>
        <div className="col">
          <section className="hero">
            <div>
              <h1 className="two-tone">AI agents that investigate payments. <span>Ask why approvals fell, and see every step, query and check behind the answer.</span></h1>
              <div className="row"><Link href={ask(OUTAGE, "investigator")} className="btn primary big">Watch an investigation</Link>
                <Link href="/overview/" className="btn quiet big">See the overview</Link></div>
              <p className="note" style={{ marginTop: 22 }}>Synthetic data. Every merchant, bank and processor is fictional.</p>
            </div>
            <div className="field">
              <div className="run-card">
                <div className="cap">Recursive investigator, synthetic data</div>
                <ol className="steps">{STEPS.map(([t, d, yes], i) => <li key={t} className={yes ? "" : "no"} style={{ "--i": i + 1 } as React.CSSProperties}>
                  <Icon name={yes ? "check" : "close"} />{t}<span className="d">{d}</span></li>)}</ol>
              </div>
              <div className="ans-card" style={{ "--i": 6 } as React.CSSProperties}>
                <div className="small faint">{OUTAGE}</div>
                <p style={{ fontSize: 17, lineHeight: 1.35 }}>An outage at processor PRC02, confirmed by an incident record.</p>
                <span className="conf corroborated">Corroborated</span>
              </div>
            </div>
          </section>

          <nav className="strip" aria-label="Agent patterns">{PATTERNS.map(([p, t, d]) =>
            <Link key={p} href={`/studio/?pattern=${p}`}><Icon name={p} size={26} />{t}<span>{d}</span></Link>)}</nav>

          <section className="sect">
            <div className="sect-head"><h2>Find the cause, not only the symptom</h2>
              <p>The investigator splits a drop by processor, issuer, wallet and product. It keeps what the data supports and shows what it ruled out.</p></div>
            <div className="duo">
              <div className="field"><div className="window">
                <h3 style={{ fontSize: 16, marginBottom: 14 }}>What explains the drop on 14 December</h3>
                <div className="scroll" tabIndex={0} role="region" aria-label="Causes tested"><table className="t"><thead><tr><th>Split</th><th>Top value</th><th>Verdict</th><th className="n">Share of the drop</th></tr></thead>
                  <tbody>{SPLITS.map(([k, v, verdict, n]) => <tr key={k}><td>{k}</td><td className="mono">{v}</td>
                    <td><span className={"conf" + (verdict === "Supported" ? " corroborated" : "")}>{verdict}</span></td><td className="n">{n}%</td></tr>)}</tbody></table></div>
                <div className="note">Shares overlap, because one payment has a processor, an issuer, a wallet and a product.</div>
              </div></div>
              <div className="stat"><b>96%</b><span>of the drop came through one processor, found in 12 read-only queries</span></div>
            </div>
          </section>

          <section className="sect">
            <div className="sect-head"><h2>Check any answer yourself</h2>
              <p>Agents plan and explain. SQL does the arithmetic, and code outside the model decides what each agent may read.</p></div>
            <div className="rule" />
            <div className="trio">
              <Field icon="governance" title="Evidence with every answer">Each answer lists the queries it used and the period they cover.</Field>
              <Field icon="fraud" title="Read-only by design">Agents get fixed tools for their own tables. They cannot write SQL, move money or block a merchant.</Field>
              <Field icon="monitoring" title="People decide">Recommendations wait for a person. Rules, a policy review and a separate judge check each report first.</Field>
            </div>
          </section>
        </div>

        <section className="band"><div className="col">
          <h2 className="two-tone">Try it now. <span>Pick a question and watch the agents answer it.</span></h2>
          <div className="tries">{TRIES.map(([q, p, cta]) => <Link key={q} href={ask(q, p)}>{q}<span>{cta}</span></Link>)}</div>
        </div></section>
      </main>

      <footer className="col"><div className="foot">
        <p>A hypothetical demo, not affiliated with any payment company. It holds no real card, customer or client data.</p>
        <p>{system && <>Running on: <Runtime system={system} /></>}</p>
      </div></footer>
    </div>
  );
}
