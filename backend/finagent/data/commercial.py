"""Commercial model for the command center: payment networks, card categories, sponsor banks, merchant clients and
pricing, business targets and network status. SYNTHETIC ONLY: every bank, processor and merchant name is invented.

Roles are kept distinct:
  payment network  Visa, Mastercard (primary), American Express, Discover: card schemes (public infrastructure names)
  processor        fictional PRC01-PRC05: authorisation / rails providers the platform routes through
  sponsor bank     fictional SB01-SB03: BIN sponsor / settlement bank that holds merchant settlement accounts
  merchant client  the platform's customers (fictional names, archetype label); the top 10 by value are named clients
  issuer           the cardholder's bank (fictional)

Every enrichment uses its own RNG stream so the original generator's random sequence, and therefore the planted
anomalies A1-A12 and their tests, are unchanged.
"""
from __future__ import annotations

from datetime import datetime, timedelta

import numpy as np
import pandas as pd

SEED_OFFSET = 1_001

NETWORKS = [  # id, display name, type, role note
    ("visa", "Visa", "card", "primary"), ("mastercard", "Mastercard", "card", "primary"),
    ("amex", "American Express", "card", "secondary"), ("discover", "Discover", "card", "secondary"),
    ("bank_rail", "Bank rails (RTP / FedNow / ACH)", "bank", "rails")]
SPONSOR_BANKS = [("SB01", "Harborline Bank", 0.5), ("SB02", "Keystone Fiduciary Bank", 0.3), ("SB03", "Meridian Trust Bank", 0.2)]
CARD_CATEGORIES = ["debit", "credit", "prepaid", "commercial"]

# segment -> (archetype label, push fixed cents, push bps, pull bps, pull fixed cents)
PRICING = {
    "gig_economy_payouts": ("Gig-platform driver payouts", 25, 20, 0, 0),
    "insurance_claims": ("Insurance claim disbursements", 50, 35, 0, 0),
    "earned_wage_access": ("Earned-wage access app", 40, 25, 210, 15),
    "marketplace": ("Online marketplace", 30, 30, 260, 20),
    "gaming_payouts": ("Gaming and esports rewards", 25, 30, 290, 20),
    "remittance": ("Domestic remittance app", 40, 35, 230, 15),
    "consumer_lending": ("Cash-advance and lending app", 40, 35, 220, 15),
    "issued_card_program": ("Neobank card program", 0, 0, 240, 10),
}
# Fictional names for the named top-10 clients, by segment. Kept deliberately unlike real brands.
CLIENT_NAMES = {
    "gig_economy_payouts": ["Copperline Payouts", "Birchpoint Courier Pay", "Kestrel Shift Pay"],
    "insurance_claims": ["Tidewater Claims", "Fennick Mutual", "Larkmoor Assurance"],
    "earned_wage_access": ["Fernhill Wage", "Saltmarsh Earn", "Dovecrest Payday"],
    "marketplace": ["Marlow Market", "Wrenfield Exchange", "Pinecairn Bazaar"],
    "gaming_payouts": ["Pebblerun Arcade", "Glimmerfold Rewards", "Starling Esports"],
    "remittance": ["Lanternway Remit", "Hollowbrook Send", "Cobalt Corridor"],
    "consumer_lending": ["Ashgrove Advance", "Oakhollow Lending", "Brambleton Credit"],
    "issued_card_program": ["Quillstone Card", "Thistledown Spend", "Harrowgate Wallet"],
}
PROTECTED = {"M0042", "M0107", "M0233", "M0150"}  # planted-anomaly merchants keep their names (tests and demos rely on them)

# Amex / Discover equivalents of the Visa reason codes, applied to disputes on those networks
REASON_EQUIV = {
    "amex": {"10.4": ("F29", "Card not present fraud"), "13.1": ("C08", "Goods / services not received"),
             "13.3": ("C32", "Goods / services damaged or defective"), "12.6.1": ("P08", "Duplicate charge"),
             "11.3": ("A02", "No valid authorization")},
    "discover": {"10.4": ("UA02", "Fraud - card not present"), "13.1": ("RG", "Non-receipt of goods or services"),
                 "13.3": ("RM", "Quality discrepancy"), "12.6.1": ("DP", "Duplicate processing"),
                 "11.3": ("AT", "Authorization noncompliance")},
}


def _rng(seed: int, k: int) -> np.random.Generator:
    return np.random.default_rng(seed + SEED_OFFSET + k)


def enrich_cards(cards: pd.DataFrame, seed: int) -> pd.DataFrame:
    """~5% of cards become Amex (credit / commercial), ~6% commercial category. Amex BINs start with 3."""
    r = _rng(seed, 1)
    n = len(cards)
    cards = cards.copy()
    amex = r.random(n) < 0.05
    cards.loc[amex, "network"] = "amex"
    cards.loc[amex, "bin6"] = ["3" + ("4" if x else "7") + b[2:] for x, b in zip(r.random(int(amex.sum())) < 0.5, cards.bin6[amex])]
    cards.loc[amex, "card_type"] = np.where(r.random(int(amex.sum())) < 0.75, "credit", "commercial")
    com = ~amex & (r.random(n) < 0.06)
    cards.loc[com, "card_type"] = "commercial"
    cards.loc[amex, "fast_funds"] = False
    return cards


def enrich_merchants(merchants: pd.DataFrame, seed: int) -> pd.DataFrame:
    r = _rng(seed, 2)
    m = merchants.copy()
    n = len(m)
    m["sponsor_bank_id"] = r.choice([b[0] for b in SPONSOR_BANKS], n, p=[b[2] for b in SPONSOR_BANKS])
    m["archetype"] = [PRICING[s][0] for s in m.segment]
    jitter = r.uniform(0.85, 1.15, n)
    m["push_fee_minor"] = np.round([PRICING[s][1] * j for s, j in zip(m.segment, jitter)]).astype(np.int64)
    m["push_fee_bps"] = np.round([PRICING[s][2] * j for s, j in zip(m.segment, jitter)]).astype(np.int64)
    m["pull_fee_bps"] = np.round([PRICING[s][3] * j for s, j in zip(m.segment, jitter)]).astype(np.int64)
    m["pull_fee_fixed_minor"] = np.array([PRICING[s][4] for s in m.segment], dtype=np.int64)
    m["pricing_plan"] = np.where(jitter < 0.95, "enterprise", np.where(jitter > 1.08, "standard", "growth"))
    m["client_tier"] = "standard"
    return m


def name_top_clients(merchants: pd.DataFrame, txns: pd.DataFrame, k: int = 10, per_archetype: int = 2) -> pd.DataFrame:
    """Top k merchant clients by revenue (price x approved volume), at most `per_archetype` per segment so the demo
    portfolio spans the book (documented in the UI), become named 'top10' clients with fictional names."""
    a = txns[txns.status == "approved"][["merchant_id", "txn_type", "amount_minor"]]
    m = merchants.set_index("merchant_id")
    val = _fee(a, m).groupby(a.merchant_id.to_numpy()).sum().sort_values(ascending=False)
    used: dict[str, int] = {}
    picked: list[str] = []
    per_seg: dict[str, int] = {}
    for mid in val.index:
        s = m.loc[mid, "segment"]
        if per_seg.get(s, 0) < per_archetype:
            picked.append(mid)
            per_seg[s] = per_seg.get(s, 0) + 1
        if len(picked) == k:
            break
    for mid in picked:
        m.loc[mid, "client_tier"] = "top10"
        if mid in PROTECTED:
            continue
        s = m.loc[mid, "segment"]
        i = used.get(s, 0)
        used[s] = i + 1
        names = CLIENT_NAMES[s]
        m.loc[mid, "merchant_name"] = names[i] if i < len(names) else f"{names[0]} {i + 1}"
    return m.reset_index()


def chargeback_networks(cb: pd.DataFrame, txns: pd.DataFrame) -> pd.DataFrame:
    """Disputes carry the card's actual network; Amex / Discover disputes use those networks' reason codes."""
    cb = cb.copy()
    net = cb.txn_id.map(txns.set_index("txn_id").network)
    cb["network"] = net.to_numpy()
    for n, table in REASON_EQUIV.items():
        sel = (net == n).to_numpy()
        codes = cb.loc[sel, "reason_code"]
        cb.loc[sel, "reason_description"] = [table.get(c, (c, d))[1] for c, d in zip(codes, cb.loc[sel, "reason_description"])]
        cb.loc[sel, "reason_code"] = [table.get(c, (c, ""))[0] for c in codes]
    return cb


def _fee(t: pd.DataFrame, m_indexed: pd.DataFrame) -> pd.Series:
    p = m_indexed.loc[t.merchant_id, ["push_fee_minor", "push_fee_bps", "pull_fee_bps", "pull_fee_fixed_minor"]]
    am = t.amount_minor.to_numpy()
    is_pull = t.txn_type.isin(["pull_from_card", "card_purchase"]).to_numpy()
    fee = np.where(is_pull, am * p.pull_fee_bps.to_numpy() // 10_000 + p.pull_fee_fixed_minor.to_numpy(),
                   am * p.push_fee_bps.to_numpy() // 10_000 + p.push_fee_minor.to_numpy())
    return pd.Series(fee.astype(np.int64), index=t.index)


def merchant_fees(fees: pd.DataFrame, txns: pd.DataFrame, merchants: pd.DataFrame) -> pd.DataFrame:
    """Revenue: what the platform charges the merchant client per approved transaction (integer cents).
    Push / A2A: fixed + bps; pulls and purchases: bps + fixed (interchange-plus style, so interchange is a cost)."""
    t = txns.set_index("txn_id").loc[fees.txn_id, ["merchant_id", "txn_type", "amount_minor"]].reset_index(drop=True)
    fees = fees.copy()
    fees["merchant_fee_minor"] = _fee(t, merchants.set_index("merchant_id")).to_numpy()
    return fees


def network_degradation(auth: pd.DataFrame, txns: pd.DataFrame, anchor: datetime, seed: int) -> tuple[pd.DataFrame, dict]:
    """A13: Mastercard network latency degradation, 18:00-20:00 UTC eight days before the anchor (no declines)."""
    r = _rng(seed, 3)
    lo = pd.Timestamp(anchor.date() - timedelta(days=8)) + pd.Timedelta(hours=18)
    hi = lo + pd.Timedelta(hours=2)
    net = auth.txn_id.map(txns.set_index("txn_id").network)
    sel = ((auth.event_type == "auth_response") & (net == "mastercard") & (auth.event_ts >= lo) & (auth.event_ts < hi)).to_numpy()
    auth = auth.copy()
    auth.loc[sel, "latency_ms"] = (auth.loc[sel, "latency_ms"].to_numpy() * r.uniform(4, 9, int(sel.sum()))).astype(np.int64)
    return auth, {"start": lo, "end": hi, "affected_auths": int(sel.sum())}


def network_status_events(anchor: datetime, a13: dict) -> pd.DataFrame:
    D = lambda k: pd.Timestamp(anchor.date() - timedelta(days=k))  # noqa: E731
    rows = [
        ("NS-301", "mastercard", "degraded", "Elevated authorisation latency on network switch (synthetic)", a13["start"], a13["end"]),
        ("NS-288", "visa", "maintenance", "Scheduled network maintenance window (synthetic)", D(33) + pd.Timedelta(hours=7),
         D(33) + pd.Timedelta(hours=7, minutes=30)),
        ("NS-276", "discover", "degraded", "Intermittent timeouts, minor (synthetic)", D(51) + pd.Timedelta(hours=3),
         D(51) + pd.Timedelta(hours=3, minutes=40)),
    ]
    return pd.DataFrame(rows, columns=["status_event_id", "network_id", "status", "summary", "start_ts", "end_ts"])


def business_targets() -> pd.DataFrame:
    """Demo business targets (labelled as such in the UI). Direction: 'min' = should be at least, 'max' = at most."""
    rows = [
        ("approval_rate", "all", "all", 0.940, "min"), ("card_approval_rate", "network", "visa", 0.935, "min"),
        ("card_approval_rate", "network", "mastercard", 0.935, "min"), ("card_approval_rate", "network", "amex", 0.930, "min"),
        ("card_approval_rate", "network", "discover", 0.930, "min"), ("fraud_rate_bps", "all", "all", 90.0, "max"),
        ("chargeback_rate_bps", "all", "all", 120.0, "max"), ("net_margin_rate", "all", "all", 0.30, "min"),
        ("settlement_on_time_rate", "all", "all", 0.97, "min"), ("auth_p95_latency_ms", "all", "all", 800.0, "max"),
    ]
    return pd.DataFrame(rows, columns=["metric", "scope_type", "scope_id", "target_value", "direction"]).assign(
        label="demo target", target_id=lambda d: [f"TG{i:03d}" for i in range(1, len(d) + 1)])[
        ["target_id", "metric", "scope_type", "scope_id", "target_value", "direction", "label"]]


def dims() -> dict[str, pd.DataFrame]:
    return {
        "networks": pd.DataFrame([n[:3] + (n[3],) for n in NETWORKS], columns=["network_id", "network_name", "network_type", "network_role"]),
        "sponsor_banks": pd.DataFrame([(b[0], b[1], "synthetic BIN sponsor / settlement bank") for b in SPONSOR_BANKS],
                                      columns=["sponsor_bank_id", "sponsor_bank_name", "role"]),
    }
