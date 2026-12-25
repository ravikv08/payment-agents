"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useContext, useEffect, useState } from "react";
import { LiveContext, LiveProvider } from "./LiveProvider";
import { useApi } from "@/lib/api";
import { when } from "@/lib/format";

const NAV: [string, string, string?][] = [
  ["Overview", ""],
  ["/", "Executive Overview"],
  ["/live/", "Live Payment Health"],
  ["/alerts/", "Alerts & Incidents", "alerts"],
  ["Intelligence", ""],
  ["/networks/", "Payment Networks"],
  ["/merchants/", "Merchant Intelligence"],
  ["/fraud/", "Fraud & Risk"],
  ["/settlement/", "Settlement & Recon"],
  ["Agents", ""],
  ["/studio/", "Agent Studio"],
  ["/monitoring/", "Persistent Monitoring"],
  ["/data-chat/", "Data Chat (Genie)"],
  ["/governance/", "Evaluations & Governance"],
  ["/market-context/", "Market Context"],
];

function ThemeToggle() {
  const [t, setT] = useState<string>("system");
  useEffect(() => { setT(localStorage.getItem("theme") || "system"); }, []);
  const set = (v: string) => {
    setT(v);
    if (v === "system") { localStorage.removeItem("theme"); document.documentElement.removeAttribute("data-theme"); }
    else { localStorage.setItem("theme", v); document.documentElement.setAttribute("data-theme", v); }
  };
  return (
    <div className="seg" role="group" aria-label="Theme">
      {["light", "system", "dark"].map((v) => (
        <button key={v} className={t === v ? "on" : ""} onClick={() => set(v)}>{v[0].toUpperCase() + v.slice(1)}</button>
      ))}
    </div>
  );
}

function TopBar() {
  const { system } = useContext(LiveContext);
  const live = system?.mode === "live-simulated";
  const running = live && system?.live?.running;
  return (
    <div className="top">
      <span className="chip sim" title="Every merchant, processor and bank is fictional; every number is generated.">
        Synthetic data · demo client
      </span>
      {system && (
        <span className={"chip " + (running ? "live" : "")} title={live ? "Simulated ingestion: batches land on a timer" : "Batch mode: static dataset"}>
          <span className={"dot " + (running ? "pulse" : "")} />
          {live ? (running ? "Simulated live feed" : "Simulated feed paused") : "Batch snapshot"}
          <span className="faint">· data to {when(live ? system.live?.sim_now : system.as_of)}</span>
        </span>
      )}
      {system && (
        <span className="chip" title="Model and warehouse in use">
          {system.llm === "standin" ? "Deterministic stand-in (no Claude calls)" : `LLM: ${system.llm}`} · {system.data_backend === "local" ? "Local DuckDB" : "Databricks SQL"}
        </span>
      )}
      <span className="grow" />
      <ThemeToggle />
    </div>
  );
}

function Nav() {
  const path = usePathname() || "/";
  const { data } = useApi<any>("/api/v1/alerts", 30000);
  const active = data?.alerts?.filter((a: any) => a.active && a.status !== "resolved").length ?? 0;
  return (
    <nav className="side">
      <Link href="/" className="brand">
        <span className="brand-mark">F</span>
        <span>FinAgent<small>Payment Intelligence</small></span>
      </Link>
      <div className="nav">
        {NAV.map(([href, label, badge]) =>
          label === "" ? <div className="sec" key={href}>{href}</div> : (
            <Link key={href} href={href} className={path === href || (href !== "/" && path.startsWith(href)) ? "on" : ""}>
              {label}
              {badge === "alerts" && active > 0 && <span className="badge" aria-label={`${active} active alerts`}>{active}</span>}
            </Link>
          ))}
      </div>
      <div className="side-foot">Hypothetical demo. Not affiliated with any payment company. No real card or personal data.</div>
    </nav>
  );
}

export function Shell({ children }: { children: React.ReactNode }) {
  return (
    <LiveProvider>
      <div className="shell">
        <Nav />
        <div className="main">
          <TopBar />
          <main className="content">{children}</main>
        </div>
      </div>
    </LiveProvider>
  );
}
