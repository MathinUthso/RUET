"""400 error codes (Problem Statement §7, §8.4): every event type, presence before types."""
import copy
import json

import pytest

from app.validation import Invalid, validate
from tests.helpers import CUST, NightClient, ts

pytestmark = pytest.mark.anyio


def _nc():
    return NightClient(None)


def base_events():
    n = _nc()
    n.seq = 1
    evs = {
        "TRANSFER": n.transfer(1, 100),
        "MFS_CASHOUT": n.cashout(1, 100, memo="x"),
        "CARD_TXN": n.card(1, 100),
        "BILL_PAY": n.bill(1, 100),
        "SALARY_CREDIT": n.salary(1, 100),
        "REMITTANCE_IN": n.remit(1, 100),
        "LOGIN": n.login(1, True),
        "SIM_SWAP": n.sim_swap(1),
        "ANALYST_VERDICT": n.verdict(1, 1, "FRAUD"),
        "RULES_UPDATE": n.rules_update(1, []),
        "SESSION_END": n.end(1),
        "PASSWORD_RESET": n.ev("PASSWORD_RESET", 1, customer=CUST, device_id="D", method="SMS_OTP"),
        "DEVICE_CHANGE": n.ev("DEVICE_CHANGE", 1, customer=CUST, old_device_id="D",
                              new_device_id="E"),
        "BENEFICIARY_ADD": n.ev("BENEFICIARY_ADD", 1, customer=CUST,
                                beneficiary={"account_id": "X", "bank": "B", "name": "N"}),
    }
    evs["SESSION_START"] = dict(n.start_ev(), seq=1)
    return evs


def code(ev):
    try:
        validate(ev)
    except Invalid as e:
        return e.code
    return None


@pytest.mark.parametrize("t", sorted(base_events()))
def test_base_events_are_valid(t):
    assert code(base_events()[t]) is None


REQUIRED = {
    "TRANSFER": ["customer", "account_id", "amount", "rail", "device_id", "geo", "counterparty"],
    "MFS_CASHOUT": ["customer", "account_id", "amount", "agent_id", "geo"],
    "CARD_TXN": ["customer", "account_id", "amount", "card_id", "merchant", "entry_mode"],
    "BILL_PAY": ["customer", "account_id", "amount", "biller_category"],
    "SALARY_CREDIT": ["customer", "account_id", "amount", "source"],
    "REMITTANCE_IN": ["customer", "account_id", "amount", "source_country"],
    "LOGIN": ["customer", "device_id", "geo", "success"],
    "SIM_SWAP": ["customer"],
    "ANALYST_VERDICT": ["ref_seq", "verdict"],
    "RULES_UPDATE": ["rules"],
    "SESSION_START": ["config"],
    "PASSWORD_RESET": ["customer", "device_id", "method"],
    "DEVICE_CHANGE": ["customer", "old_device_id", "new_device_id"],
    "BENEFICIARY_ADD": ["customer", "beneficiary"],
}
ENVELOPE = ["session_id", "seq", "ts", "received_at", "type"]


@pytest.mark.parametrize("t,f", [(t, f) for t, fs in REQUIRED.items() for f in fs + ENVELOPE])
@pytest.mark.parametrize("how", ["absent", "null"])
def test_missing_field(t, f, how):
    ev = base_events()[t]
    if how == "absent":
        ev.pop(f)
    else:
        ev[f] = None
    assert code(ev) == "MISSING_FIELD"


WRONG = {
    "seq": [0, -1, 1.0, True, "2"], "ts": ["2026-12-10T22:00:00Z", "2026-12-10 22:00:00+06:00",
                                           "2026-13-10T22:00:00+06:00", "x", 5],
    "session_id": [5, ["S"]], "amount": [0, -5, 15000.0, True, "100"],
    "rail": ["npsb", "SWIFT"], "entry_mode": ["online", "ATM"], "verdict": ["fraud", "MAYBE"],
    "success": ["true", 1, 0], "ref_seq": [0, "1", 1.5], "customer": ["C-1", []],
    "counterparty": ["X"], "merchant": ["M"], "beneficiary": [[]], "account_id": [7],
    "rules": [[]], "config": ["c"], "type": [5],
}


@pytest.mark.parametrize("t,f,bad", [(t, f, b) for t, fs in REQUIRED.items()
                                     for f in fs + ENVELOPE if f in WRONG for b in WRONG[f]
                                     if not (f == "type")])
def test_invalid_field(t, f, bad):
    ev = base_events()[t]
    ev[f] = bad
    assert code(ev) == "INVALID_FIELD"


def test_type_not_string_and_unknown_type():
    ev = base_events()["SIM_SWAP"]
    assert code(dict(ev, type=5)) == "INVALID_FIELD"
    assert code(dict(ev, type="SIMSWAP")) == "UNKNOWN_TYPE"
    assert code(dict(ev, type="sim_swap")) == "UNKNOWN_TYPE"


def test_unknown_type_beats_missing_type_fields():
    assert code({"type": "NOPE"}) == "UNKNOWN_TYPE"


def test_missing_beats_invalid_anywhere():
    ev = base_events()["TRANSFER"]
    ev["amount"] = "bad"
    ev.pop("geo")
    assert code(ev) == "MISSING_FIELD"
    ev = base_events()["TRANSFER"]
    ev["amount"] = "bad"
    ev["customer"] = dict(CUST, segment=None)
    assert code(ev) == "MISSING_FIELD"


@pytest.mark.parametrize("sub", ["id", "segment", "age_band", "account_age_days",
                                 "last_active_days", "avg_monthly_out", "home_geo"])
def test_customer_subfields(sub):
    ev = base_events()["LOGIN"]
    ev["customer"] = {k: v for k, v in CUST.items() if k != sub}
    assert code(ev) == "MISSING_FIELD"
    bad = {"id": 1, "segment": "RICH", "age_band": "60-", "account_age_days": -1,
           "last_active_days": 1.5, "avg_monthly_out": True, "home_geo": 3}[sub]
    ev["customer"] = dict(CUST, **{sub: bad})
    assert code(ev) == "INVALID_FIELD"


def test_counterparty_first_seen_key_required_value_nullable():
    ev = base_events()["TRANSFER"]
    assert ev["counterparty"]["first_seen"] is None and code(ev) is None
    del ev["counterparty"]["first_seen"]
    assert code(ev) == "MISSING_FIELD"
    for bad in ["2026/12/01", "2026-02-30", 20261201, "1-1-1"]:
        ev["counterparty"]["first_seen"] = bad
        assert code(ev) == "INVALID_FIELD", bad
    ev["counterparty"]["first_seen"] = "2026-12-01"
    assert code(ev) is None
    for sub in ("account_id", "bank", "name"):
        e2 = base_events()["TRANSFER"]
        e2["counterparty"][sub] = None
        assert code(e2) == "MISSING_FIELD"


@pytest.mark.parametrize("t,obj,subs", [("CARD_TXN", "merchant", ["id", "category", "country"]),
                                        ("BENEFICIARY_ADD", "beneficiary",
                                         ["account_id", "bank", "name"])])
def test_nested_object_fields(t, obj, subs):
    for s in subs:
        ev = base_events()[t]
        del ev[obj][s]
        assert code(ev) == "MISSING_FIELD"
        ev = base_events()[t]
        ev[obj][s] = 7
        assert code(ev) == "INVALID_FIELD"


def test_memo_optional_null_string_ok_other_types_invalid():
    for t in ("TRANSFER", "MFS_CASHOUT"):
        ev = base_events()[t]
        for m in (None, "", "টাকা পাঠাও"):
            ev["memo"] = m
            assert code(ev) is None
        ev.pop("memo")
        assert code(ev) is None
        ev["memo"] = 5
        assert code(ev) == "INVALID_FIELD"


def test_unknown_extra_fields_are_ignored():
    ev = base_events()["TRANSFER"]
    ev["extra"] = {"deep": [1, 2]}
    ev["customer"] = dict(CUST, vip=True)
    ev["counterparty"]["iban"] = None
    assert code(ev) is None


def test_received_before_ts_is_invalid_equal_ok():
    ev = base_events()["LOGIN"]
    ev["received_at"] = ts(0)
    ev["ts"] = ts(0, 1)
    assert code(ev) == "INVALID_FIELD"
    ev["received_at"] = ev["ts"]
    assert code(ev) is None


def test_session_start_config_and_ruleset_internals():
    def start():
        return base_events()["SESSION_START"]
    for f in ("night_start", "night_end", "hold_capacity_per_hour", "gap_timeout_ms",
              "accounts", "rules"):
        ev = start()
        del ev["config"][f]
        assert code(ev) == "MISSING_FIELD", f
    ev = start()
    ev["config"]["gap_timeout_ms"] = "1500"
    assert code(ev) == "INVALID_FIELD"
    ev = start()
    ev["config"]["accounts"][0]["balance"] = 1.5
    assert code(ev) == "INVALID_FIELD"
    ev = start()
    del ev["config"]["accounts"][0]["customer_id"]
    assert code(ev) == "MISSING_FIELD"
    ev = start()
    ev["config"]["rules"]["default"] = {"decision": "MAYBE", "reason": "NONE"}
    assert code(ev) == "INVALID_FIELD"
    ev = start()
    ev["config"]["rules"]["rules"] = [{"id": "R", "priority": 1, "enabled": "yes", "text": "t"}]
    assert code(ev) == "INVALID_FIELD"
    ev = start()
    ev["config"]["rules"]["rules"] = [{"id": "R", "priority": 1, "text": "t"}]
    assert code(ev) == "MISSING_FIELD"


def test_rules_update_ruleset_internals():
    ev = base_events()["RULES_UPDATE"]
    ev["rules"]["default"]["reason"] = "WHATEVER"
    assert code(ev) == "INVALID_FIELD"
    ev = base_events()["RULES_UPDATE"]
    del ev["rules"]["rules"]
    assert code(ev) == "MISSING_FIELD"


# ---------------------------------------------------------------- over HTTP
async def test_http_malformed_json_variants(client):
    n = NightClient(client)
    for raw in [b"{", b"", b"null", b"[1,2]", b"\"str\"", b"42", b"\xff\xfe",
                b'{"seq": NaN}', b'{"amount": Infinity}']:
        assert await n.post_raw(raw) == (400, {"error": "MALFORMED_JSON"}), raw


async def test_http_unknown_session_and_account(client):
    n = NightClient(client)
    assert await n.post(n.login(1, True, seq=2)) == (400, {"error": "UNKNOWN_SESSION"})
    await n.start()
    assert await n.post(n.transfer(1, 10, account="A-404")) == (400, {"error": "UNKNOWN_ACCOUNT"})
    n.seq -= 1
    assert await n.post(n.transfer(1, 10, rail="INTERNAL", payee="A-404")) == \
        (400, {"error": "UNKNOWN_ACCOUNT"})
    n.seq -= 1
    # an external payee need not be a known account
    assert (await n.post(n.transfer(1, 10, payee="EXT-1")))[0] == 200


async def test_http_400_does_not_take_the_turn(client):
    n = NightClient(client)
    await n.start()
    bad = n.transfer(1, 10)
    bad["amount"] = -1
    assert await n.post(bad) == (400, {"error": "INVALID_FIELD"})
    good = dict(bad, amount=10)
    s, b = await n.post(good)                    # same seq, now valid: processed normally
    assert s == 200 and b["decision"] == "APPROVE"
    assert await n.post(bad) == (400, {"error": "INVALID_FIELD"})   # 400 is re-validated
    assert await n.post(good) == (s, b)


async def test_http_bangla_utf8_roundtrip(client):
    n = NightClient(client)
    await n.start()
    raw = json.dumps(n.transfer(1, 10, memo="টাকা পাঠাও"), ensure_ascii=False).encode("utf-8")
    s, b = await n.post_raw(raw)
    assert s == 200


async def test_health(client):
    r = await client.get("/health")
    assert r.status_code == 200 and r.json() == {"status": "ok"}
