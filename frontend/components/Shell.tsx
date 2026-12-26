"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useContext, useEffect, useState } from "react";
import { LiveContext, LiveProvider } from "./LiveProvider";
import { useApi } from "@/lib/api";
import { when } from "@/lib/format";
import { Icon, IconName, Mark } from "./icons";

type Link_ = { href: string; label: string; icon: IconName; badge?: boolean };
const NAV: [string, Link_[]][] = [
  ["Agents", [
    { href: "/studio/", label: "Agent Studio", icon: "studio" },
    { href: "/monitoring/", label: "Persistent Monitoring", icon: "monitoring" },
    { href: "/data-chat/", label: "Data Chat (Genie)", icon: "chat" }]],
  ["Operations", [
    { href: "/overview/", label: "Executive Overview", icon: "overview" },
    { href: "/live/", label: "Live Payment Health", icon: "live" },
    { href: "/alerts/", label: "Alerts & Incidents", icon: "alerts", badge: true }]],
  ["Intelligence", [
    { href: "/networks/", label: "Payment Networks", icon: "networks" },
    { href: "/merchants/", label: "Merchant Intelligence", icon: "merchants" },
    { href: "/fraud/", label: "Fraud & Risk", icon: "fraud" },
    { href: "/settlement/", label: "Settlement & Recon", icon: "settlement" }]],
  ["Trust", [
    { href: "/governance/", label: "Evaluations & Governance", icon: "governance" },
    { href: "/market-context/", label: "Market Context", icon: "context" }]],
];

const THEMES: [string, IconName, string][] = [["light", "sun", "Light theme"], ["system", "system", "Match system theme"], ["dark", "moon", "Dark theme"]];
export function ThemeToggle() {
  const [t, setT] = useState<string>("system");
  useEffect(() => { setT(localStorage.getItem("theme") || "system"); }, []);
  const set = (v: string) => {
    setT(v);
    if (v === "system") { localStorage.removeItem("theme"); document.documentElement.removeAttribute("data-theme"); }
    else { localStorage.setItem("theme", v); document.documentElement.setAttribute("data-theme", v); }
  };
  return (
    <div className="seg icons" role="group" aria-label="Theme">
      {THEMES.map(([v, icon, label]) => (
        <button key={v} type="button" title={label} aria-label={label} aria-pressed={t === v} className={t === v ? "on" : ""} onClick={() => set(v)}><Icon name={icon} /></button>
      ))}
    </div>
  );
}

/** What this instance runs on. Shown on every page, because a stand-in must never look like a live integration. */
export function Runtime({ system }: { system: any }) {
  return <>{system.llm === "standin" ? "Deterministic stand-in, no Claude calls" : `Model: ${system.llm}`}, {system.data_backend === "local" ? "local DuckDB" : "Databricks SQL"}</>;
}

function TopBar({ open, onMenu }: { open: boolean; onMenu: () => void }) {
  const { system } = useContext(LiveContext);
  const live = system?.mode === "live-simulated";
  const running = live && system?.live?.running;
  return (
    <header className="top">
      <button type="button" className="btn icon sm menu-btn" aria-label="Menu" aria-expanded={open} aria-controls="nav" onClick={onMenu}><Icon name="menu" /></button>
      <span className="chip sim" title="Every merchant, processor and bank is fictional; every number is generated.">Synthetic data, demo client</span>
      {system && (
        <span className="top-item wide" title={live ? "Simulated ingestion: batches land on a timer" : "Batch mode: static dataset"}>
          <span className={"dot " + (running ? "pulse" : "")} />
          {live ? (running ? "Simulated live feed" : "Simulated feed paused") : "Batch snapshot"} to {when(live ? system.live?.sim_now : system.as_of)}
        </span>
      )}
      {system && <span className="top-item wide" title="Model and warehouse in use"><Runtime system={system} /></span>}
      <span className="grow" />
      <ThemeToggle />
    </header>
  );
}

function Nav({ open }: { open: boolean }) {
  const path = usePathname() || "/";
  const { system } = useContext(LiveContext);
  const { data } = useApi<any>("/api/v1/alerts", 30000);
  const active = data?.alerts?.filter((a: any) => a.active && a.status !== "resolved").length ?? 0;
  return (
    <nav className={"side" + (open ? " open" : "")} id="nav" aria-label="Main">
      <Link href="/" className="brand"><Mark />FinAgent</Link>
      <div className="nav">
        {NAV.map(([sec, links]) => (
          <div key={sec}>
            <div className="sec">{sec}</div>
            {links.map(({ href, label, icon, badge }) => {
              const on = path.startsWith(href.slice(0, -1));
              return (
                <Link key={href} href={href} className={on ? "on" : ""} aria-current={on ? "page" : undefined}>
                  <Icon name={icon} />{label}
                  {badge && active > 0 && <span className="badge" aria-label={`${active} active alerts`}>{active}</span>}
                </Link>
              );
            })}
          </div>
        ))}
      </div>
      <div className="side-foot">
        {system && <p className="menu-only"><Runtime system={system} /></p>}
        Hypothetical demo, not affiliated with any payment company. No real card or personal data.
      </div>
    </nav>
  );
}

export function Shell({ children }: { children: React.ReactNode }) {
  const [open, setOpen] = useState(false);
  const path = usePathname();
  useEffect(() => setOpen(false), [path]);
  useEffect(() => {
    if (!open) return;
    const esc = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    window.addEventListener("keydown", esc);
    return () => window.removeEventListener("keydown", esc);
  }, [open]);
  if (path === "/") return <LiveProvider>{children}</LiveProvider>;  // the front page has its own frame
  return (
    <LiveProvider>
      <div className="shell">
        <Nav open={open} />
        <button type="button" className={"scrim" + (open ? " open" : "")} aria-label="Close menu" onClick={() => setOpen(false)} />
        <div className="main">
          <TopBar open={open} onMenu={() => setOpen((o) => !o)} />
          <main className="content">{children}</main>
        </div>
      </div>
    </LiveProvider>
  );
}
