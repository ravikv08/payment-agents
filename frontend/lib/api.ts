"use client";
import { useCallback, useContext, useEffect, useRef, useState } from "react";
import { LiveContext } from "@/components/LiveProvider";

export const API = process.env.NEXT_PUBLIC_API_BASE ?? "";

export async function getJSON<T = any>(path: string): Promise<T> {
  const r = await fetch(API + path, { cache: "no-store" });
  if (!r.ok) throw new Error(`${r.status} ${(await r.text()).slice(0, 200)}`);
  return r.json();
}

export async function postJSON<T = any>(path: string, body: unknown): Promise<T> {
  const r = await fetch(API + path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j?.detail ? String(typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail)) : `${r.status}`);
  return j as T;
}

/** Fetch + auto-refresh when a simulated batch lands (live mode) or every `pollMs` in batch mode. */
/** Why an empty alert list is not an all-clear. */
export const NO_ALERTS: Record<string, string> = {
  checking: "Still checking for incidents after a restart. This list fills in when the check is done.",
  failed: "Alerts are unavailable: the monitor failed to start.",
};

export function useApi<T = any>(path: string | null, pollMs = 0) {
  const { version } = useContext(LiveContext);
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const seq = useRef(0);
  const load = useCallback(async () => {
    if (!path) return;
    const my = ++seq.current;
    try {
      const d = await getJSON<T>(path);
      if (my === seq.current) { setData(d); setError(null); }
    } catch (e: any) {
      if (my === seq.current) setError(e.message);
    } finally {
      if (my === seq.current) setLoading(false);
    }
  }, [path]);
  useEffect(() => { setLoading(true); load(); }, [load, version]);
  useEffect(() => {
    if (!pollMs) return;
    const t = setInterval(load, pollMs);
    return () => clearInterval(t);
  }, [load, pollMs]);
  return { data, error, loading, reload: load };
}

export type AgentEvent = { kind: string; run_id: string; [k: string]: any };

/** Stream an agent run (SSE over POST). Calls onEvent for every event; resolves on completion. */
export async function streamAsk(body: { question: string; pattern: string; alert_id?: string; slow_motion?: number },
                                onEvent: (e: AgentEvent) => void, signal?: AbortSignal) {
  const r = await fetch(API + "/api/ask", { method: "POST", headers: { "Content-Type": "application/json" },
                                           body: JSON.stringify(body), signal });
  if (!r.ok || !r.body) throw new Error((await r.json().catch(() => null))?.detail ?? `${r.status}`);
  const reader = r.body.getReader();
  const dec = new TextDecoder();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let i;
    while ((i = buf.indexOf("\n\n")) >= 0) {
      const chunk = buf.slice(0, i);
      buf = buf.slice(i + 2);
      const line = chunk.split("\n").find((l) => l.startsWith("data: "));
      if (line) onEvent(JSON.parse(line.slice(6)));
    }
  }
}
