"use client";
import { useApi } from "@/lib/api";
import { Card, Loading, PageHead } from "@/components/ui";

export default function MarketContext() {
  const { data } = useApi<any>("/api/v1/market-context");
  return (
    <>
      <PageHead title="Market Context" sub="Publicly documented relationships of the push-to-card processor this demo is modelled on. Listed for context only." />
      <Card>
        {!data ? <Loading /> : (
          <div className="stack">
            <div className="banner">{data.note}</div>
            <table className="t"><thead><tr><th>Party</th><th>Relationship (as publicly documented)</th><th>Source</th></tr></thead>
              <tbody>{data.sources.map((s: any) => <tr key={s.party}><td><b>{s.party}</b></td><td>{s.relationship}</td>
                <td className="small"><a href={s.url} target="_blank" rel="noopener noreferrer" style={{ textDecoration: "underline" }}>{new URL(s.url).hostname}</a></td></tr>)}</tbody></table>
            <div className="small faint">Sources checked {data.checked}. Relationships can change; verify before relying on them. Not an endorsement, and no affiliation is implied.</div>
          </div>
        )}
      </Card>
    </>
  );
}
