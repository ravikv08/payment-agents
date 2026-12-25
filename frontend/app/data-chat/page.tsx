"use client";
import { useEffect, useRef, useState } from "react";
import { getJSON, postJSON, useApi } from "@/lib/api";
import { Card, Err, PageHead } from "@/components/ui";

type Part = { kind: "text" | "query"; text: string; sql?: string; columns?: string[]; rows?: (string | null)[][]; truncated?: boolean };
type Turn = { q: string; status: string; parts?: Part[]; error?: string };
const STEP: Record<string, string> = { SUBMITTED: "Sent", FILTERING_CONTEXT: "Choosing tables", ASKING_AI: "Writing SQL",
  PENDING_WAREHOUSE: "Waiting for the warehouse", EXECUTING_QUERY: "Running the query" };

/** Genie writes light markdown. Only bold and bullets are shown; everything else stays plain text, never HTML. */
function Prose({ text }: { text: string }) {
  const bold = (s: string) => s.split(/\*\*(.+?)\*\*/g).map((x, i) => (i % 2 ? <b key={i}>{x}</b> : x));
  const blocks: string[][] = [];
  for (const line of text.split("\n")) {
    const item = /^\s*[-*] /.test(line), last = blocks[blocks.length - 1];
    if (!line.trim()) continue;
    if (item && last && /^\s*[-*] /.test(last[0])) last.push(line);
    else blocks.push([line]);
  }
  return <>{blocks.map((b, i) => /^\s*[-*] /.test(b[0])
    ? <ul key={i} style={{ margin: 0, paddingLeft: 20 }}>{b.map((l, j) => <li key={j}>{bold(l.replace(/^\s*[-*] /, ""))}</li>)}</ul>
    : <div key={i}>{bold(b[0])}</div>)}</>;
}

function Answer({ t }: { t: Turn }) {
  if (t.error) return <div className="err">{t.error}</div>;
  if (!t.parts) return <div className="small faint" role="status">{STEP[t.status] ?? "Working"}…</div>;
  if (!t.parts.length) return <div className="small faint">Genie returned no answer. Try naming a metric and a time window.</div>;
  return (
    <div className="stack">
      {t.parts.map((p, i) => (
        <div className="stack" key={i}>
          {p.text && <Prose text={p.text} />}
          {!!p.columns?.length && (
            <div style={{ overflowX: "auto" }}>
              <table className="t"><thead><tr>{p.columns.map((c) => <th key={c}>{c}</th>)}</tr></thead>
                <tbody>{p.rows!.map((r, j) => <tr key={j}>{r.map((v, k) => <td key={k}>{v ?? "–"}</td>)}</tr>)}</tbody></table>
              {p.truncated && <div className="small faint">Showing the first {p.rows!.length} rows.</div>}
            </div>
          )}
          {p.sql && <details><summary className="small">SQL Genie wrote</summary>
            <pre className="small" style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{p.sql}</pre></details>}
        </div>
      ))}
    </div>
  );
}

export default function DataChat() {
  const { data: info, error } = useApi<any>("/api/v1/data-chat");
  const [q, setQ] = useState("");
  const [turns, setTurns] = useState<Turn[]>([]);
  const [conv, setConv] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);

  const ask = async (question: string) => {
    if (!question.trim() || busy) return;
    const at = turns.length;
    const patch = (p: Partial<Turn>) => alive.current && setTurns((ts) => ts.map((t, i) => (i === at ? { ...t, ...p } : t)));
    setTurns((ts) => [...ts, { q: question.trim(), status: "SUBMITTED" }]);
    setQ(""); setBusy(true);
    try {
      const m = await postJSON("/api/v1/data-chat", { question: question.trim(), conversation_id: conv });
      setConv(m.conversation_id);
      const until = Date.now() + 5 * 60_000;
      for (;;) {
        const r = await getJSON(`/api/v1/data-chat/${m.conversation_id}/${m.message_id}`);
        patch({ status: r.status, parts: r.done && !r.error ? r.parts ?? [] : undefined, error: r.error });
        if (r.done || !alive.current) break;
        if (Date.now() > until) throw new Error("Genie took longer than 5 minutes. Ask again, or try a narrower question.");
        await new Promise((ok) => setTimeout(ok, 2500));
      }
    } catch (e: any) { patch({ error: e.message }); }
    if (alive.current) setBusy(false);
  };

  return (
    <>
      <PageHead title="Data Chat" sub="Ask the payments data a question in plain English. For investigations with checked evidence, use Agent Studio."
        right={turns.length > 0 && <button className="btn" disabled={busy} onClick={() => { setTurns([]); setConv(null); }}>New chat</button>} />
      <Err e={error} />
      {info && (
        <Card>
          <div className="stack">
            <div className="banner">{info.label}</div>
            {!info.configured && <div className="err">Data Chat is not connected. It needs a Databricks Genie space and has no local stand-in.</div>}
            {turns.length === 0 && info.configured && <div className="row">{info.examples.map((x: string) =>
              <button className="btn sm" key={x} onClick={() => ask(x)}>{x}</button>)}</div>}
            {turns.map((t, i) => <div className="stack" key={i}><b>{t.q}</b><Answer t={t} /></div>)}
            <form className="row" onSubmit={(e) => { e.preventDefault(); ask(q); }}>
              <input value={q} onChange={(e) => setQ(e.target.value)} disabled={!info.configured} maxLength={2000} aria-label="Question"
                placeholder="Which merchants had the most disputes last month?"
                style={{ flex: 1, minWidth: 0, padding: "8px 12px", borderRadius: 9, border: "1px solid var(--line-strong)", background: "var(--surface)", color: "var(--ink)" }} />
              <button className="btn primary" disabled={busy || !info.configured || !q.trim()}>{busy ? "Working…" : "Ask"}</button>
            </form>
          </div>
        </Card>
      )}
    </>
  );
}
