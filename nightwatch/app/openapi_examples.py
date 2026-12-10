"""Runnable example events for the Swagger page (/docs). Not used by request handling."""

_CUSTOMER = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 400,
             "last_active_days": 1, "avg_monthly_out": 30000, "home_geo": "Dhaka"}
DECIDE_EXAMPLES = {
    "1_session_start": {"summary": "1. SESSION_START (change session_id for a fresh night)", "value": {
        "session_id": "DEMO-1", "seq": 1, "type": "SESSION_START",
        "ts": "2026-12-10T22:00:00+06:00", "received_at": "2026-12-10T22:00:01+06:00",
        "config": {"night_start": "2026-12-10T22:00:00+06:00",
                   "night_end": "2026-12-11T03:30:00+06:00",
                   "hold_capacity_per_hour": 5, "gap_timeout_ms": 1500,
                   "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 100000}],
                   "rules": {"version": "demo", "default": {"decision": "APPROVE", "reason": "NONE"},
                             "rules": [{"id": "R-BIG", "priority": 1, "enabled": True,
                                        "text": "If the amount is more than 20000 Taka, hold it as "
                                                "a social engineering scam and keep checking the "
                                                "rest."}]}}}},
    "2_transfer": {"summary": "2. TRANSFER (amount > 20000 -> HOLD by R-BIG)", "value": {
        "session_id": "DEMO-1", "seq": 2, "type": "TRANSFER",
        "ts": "2026-12-10T22:05:00+06:00", "received_at": "2026-12-10T22:05:01+06:00",
        "customer": _CUSTOMER, "account_id": "A-1", "amount": 25000, "rail": "NPSB",
        "device_id": "D-1", "geo": "Dhaka", "memo": "rent",
        "counterparty": {"account_id": "X-9", "bank": "B", "name": "N",
                         "first_seen": "2026-11-01"}}},
    "3_session_end": {"summary": "3. SESSION_END", "value": {
        "session_id": "DEMO-1", "seq": 3, "type": "SESSION_END",
        "ts": "2026-12-10T22:10:00+06:00", "received_at": "2026-12-10T22:10:01+06:00"}},
}
