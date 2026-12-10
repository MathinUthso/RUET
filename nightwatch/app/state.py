"""Per-night bank state: accounts, holds, capacity, confirmed-fraud payees, history."""
from __future__ import annotations

from dataclasses import dataclass, field

from .util import parse_ts, epoch, dhaka


@dataclass
class Account:
    account_id: str
    customer_id: str
    balance: int          # settled balance (credits - approved/captured debits)
    held: int = 0         # sum of open holds
    frozen: bool = False

    @property
    def available(self) -> int:
        return self.balance - self.held


@dataclass
class Hold:
    seq: int
    account_id: str
    amount: int
    internal_to: str | None
    open: bool = True


@dataclass
class Rec:
    """One processed event in the night's history."""
    seq: int
    type: str
    t: int            # epoch seconds of ts
    ev: dict


@dataclass
class Night:
    session_id: str
    config: dict
    accounts: dict[str, Account] = field(default_factory=dict)
    hold_capacity: int = 0
    gap_timeout_ms: int = 1500
    history: list[Rec] = field(default_factory=list)
    by_seq: dict[int, Rec] = field(default_factory=dict)
    decisions: dict[int, str] = field(default_factory=dict)   # seq -> stored final decision
    holds: dict[int, Hold] = field(default_factory=dict)
    hold_counts: dict[tuple, int] = field(default_factory=dict)
    fraud_payees: set = field(default_factory=set)
    ruleset: dict | None = None   # compiled ruleset

    @classmethod
    def from_config(cls, session_id: str, config: dict) -> "Night":
        n = cls(session_id=session_id, config=config)
        for a in config.get("accounts", []):
            n.accounts[a["account_id"]] = Account(a["account_id"], a.get("customer_id"), a["balance"])
        n.hold_capacity = config.get("hold_capacity_per_hour", 0)
        n.gap_timeout_ms = config.get("gap_timeout_ms", 1500)
        return n

    def record(self, ev: dict) -> Rec:
        rec = Rec(ev["seq"], ev["type"], epoch(parse_ts(ev["ts"])), ev)
        self.history.append(rec)
        self.by_seq[rec.seq] = rec
        return rec

    @staticmethod
    def hour_bucket(ts: str) -> tuple:
        d = dhaka(parse_ts(ts))
        return (d.year, d.month, d.day, d.hour)
