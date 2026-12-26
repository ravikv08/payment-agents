export const money = (minor: number | null | undefined, compact = true) => {
  if (minor == null || Number.isNaN(minor)) return "–";
  const v = minor / 100;
  if (compact && Math.abs(v) >= 1e6) return `$${(v / 1e6).toFixed(2)}M`;
  if (compact && Math.abs(v) >= 1e4) return `$${(v / 1e3).toFixed(1)}k`;
  return `$${v.toLocaleString("en-US", Math.abs(v) < 100 && !Number.isInteger(v) ? { minimumFractionDigits: 2, maximumFractionDigits: 2 } : { maximumFractionDigits: 0 })}`;
};
export const pct = (r: number | null | undefined, d = 1) => (r == null ? "–" : `${(100 * r).toFixed(d)}%`);
export const bps = (b: number | null | undefined) => (b == null ? "–" : `${b.toFixed(0)} bps`);
export const num = (n: number | null | undefined) => (n == null ? "–" : Math.round(n).toLocaleString("en-US"));
export const ms = (n: number | null | undefined) => (n == null ? "–" : `${Math.round(n)} ms`);

export function fmtUnit(v: number | null | undefined, unit: string) {
  switch (unit) {
    case "minor": return money(v);
    case "ratio": return pct(v);
    case "bps": return bps(v);
    case "ms": return ms(v);
    default: return num(v);
  }
}

/** Relative change vs baseline, signed, for a KPI chip. */
export function deltaText(v: number | null | undefined, base: number | null | undefined, unit: string) {
  if (v == null || base == null) return null;
  if (unit === "ratio") return `${v - base >= 0 ? "+" : ""}${(100 * (v - base)).toFixed(1)} pts`;
  if (!base) return null;
  const r = (v - base) / Math.abs(base);
  return `${r >= 0 ? "+" : ""}${(100 * r).toFixed(1)}%`;
}

export const when = (iso: string | null | undefined) => {
  if (!iso) return "–";
  const d = new Date(iso.replace(" ", "T") + (iso.endsWith("Z") ? "" : "Z"));
  return d.toLocaleString("en-US", { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", timeZone: "UTC", hour12: false }) + " UTC";
};
export const day = (iso: string) => iso.slice(5, 10);

/** Fixed entity -> categorical slot (color follows the entity, never its rank). */
export const NETWORK_SLOT: Record<string, number> = { visa: 1, mastercard: 2, amex: 3, discover: 4, bank_rail: 5 };
export const NETWORK_NAME: Record<string, string> = { visa: "Visa", mastercard: "Mastercard", amex: "American Express",
  discover: "Discover", bank_rail: "Bank rail (A2A)" };
export const PROCESSOR_SLOT: Record<string, number> = { PRC01: 1, PRC02: 2, PRC03: 3, PRC04: 4, PRC05: 5 };
