"use client";
import { createContext, useEffect, useRef, useState } from "react";

type Sys = { mode: string; llm: string; data_backend: string; as_of: string; demo: boolean; operator: boolean; monitor: any; live: any } | null;
export const LiveContext = createContext<{ version: number; system: Sys; events: any[] }>({ version: 0, system: null, events: [] });

/** Subscribes to the simulator stream in live mode and bumps `version` (throttled) so pages refetch. */
export function LiveProvider({ children }: { children: React.ReactNode }) {
  const [system, setSystem] = useState<Sys>(null);
  const [version, setVersion] = useState(0);
  const [events, setEvents] = useState<any[]>([]);
  const last = useRef(0);

  useEffect(() => {
    let stop = false;
    const poll = async () => {
      try {
        const r = await fetch("/api/v1/system", { cache: "no-store" });
        if (r.ok && !stop) setSystem(await r.json());
      } catch { /* backend restarting */ }
    };
    poll();
    const t = setInterval(poll, 10000);
    return () => { stop = true; clearInterval(t); };
  }, []);

  useEffect(() => {
    if (system?.mode !== "live-simulated") return;
    const es = new EventSource("/api/v1/live/stream");
    es.onmessage = (m) => {
      const ev = JSON.parse(m.data);
      if (ev.kind !== "batch_landed") return;
      setEvents((xs) => [ev, ...xs].slice(0, 60));
      const now = Date.now();
      if (now - last.current > 2500) { last.current = now; setVersion((v) => v + 1); }
    };
    return () => es.close();
  }, [system?.mode]);

  return <LiveContext.Provider value={{ version, system, events }}>{children}</LiveContext.Provider>;
}
