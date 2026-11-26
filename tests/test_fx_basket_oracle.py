from contextlib import contextmanager
import importlib.util
import json
import sys
import types
from pathlib import Path


@contextmanager
def raises(expected_exc):
    try:
        yield
    except expected_exc:
        return
    raise AssertionError(f"Expected {expected_exc.__name__} to be raised")


SAMPLE_ECB_XML = """<?xml version="1.0" encoding="UTF-8"?>
<gesmes:Envelope xmlns:gesmes="http://www.gesmes.org/xml/2002-08-01" xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref">
  <Cube>
    <Cube time='2026-11-25'>
      <Cube currency='USD' rate='1.0935'/>
      <Cube currency='JPY' rate='174.22'/>
      <Cube currency='GBP' rate='0.83730'/>
      <Cube currency='CHF' rate='0.9085'/>
      <Cube currency='CAD' rate='1.5591'/>
      <Cube currency='AUD' rate='1.6644'/>
    </Cube>
  </Cube>
</gesmes:Envelope>"""

SAMPLE_FF_LATEST = json.dumps(
    {
        "amount": 1.0,
        "base": "EUR",
        "date": "2026-11-25",
        "rates": {
            "AUD": 1.6644,
            "CAD": 1.5591,
            "CHF": 0.9085,
            "GBP": 0.8373,
            "JPY": 174.22,
            "USD": 1.0935,
        },
    }
)

SAMPLE_FF_HIST = json.dumps(
    {
        "amount": 1.0,
        "base": "EUR",
        "date": "2025-01-15",
        "rates": {
            "AUD": 1.6616,
            "CAD": 1.4784,
            "CHF": 0.9394,
            "GBP": 0.84313,
            "JPY": 161.75,
            "USD": 1.03,
        },
    }
)


def load_module(ecb_status=200, ecb_body=SAMPLE_ECB_XML, ff_status=200, ff_body=SAMPLE_FF_LATEST, hist_body=SAMPLE_FF_HIST):
    genlayer_mod = types.ModuleType("genlayer")

    class _MockContract:
        pass

    class _MockTreeMap(dict):
        def __class_getitem__(cls, item):
            return cls

    class _MockDynArray(list):
        def __class_getitem__(cls, item):
            return cls

    class _MockAddress(str):
        pass

    class _MockU256(int):
        pass

    class _MockResponse:
        def __init__(self, status, body_str):
            self.status = status
            self.body = body_str.encode("utf-8")

    state = {
        "ecb_status": ecb_status,
        "ecb_body": ecb_body,
        "ff_status": ff_status,
        "ff_body": ff_body,
        "hist_body": hist_body,
    }

    def mock_get(url):
        if "ecb.europa.eu" in url:
            return _MockResponse(state["ecb_status"], state["ecb_body"])
        if "/v1/latest" in url:
            return _MockResponse(state["ff_status"], state["ff_body"])
        return _MockResponse(state["ff_status"], state["hist_body"])

    gl_ns = types.SimpleNamespace()
    gl_ns.Contract = _MockContract
    gl_ns.public = types.SimpleNamespace(write=lambda fn: fn, view=lambda fn: fn)
    gl_ns.message = types.SimpleNamespace(sender_address=_MockAddress("0x1111111111111111111111111111111111111111"))
    gl_ns.nondet = types.SimpleNamespace(web=types.SimpleNamespace(get=mock_get))
    gl_ns.eq_principle = types.SimpleNamespace(strict_eq=lambda fn: fn())

    genlayer_mod.gl = gl_ns
    genlayer_mod.TreeMap = _MockTreeMap
    genlayer_mod.DynArray = _MockDynArray
    genlayer_mod.Address = _MockAddress
    genlayer_mod.u256 = _MockU256
    sys.modules["genlayer"] = genlayer_mod

    path = Path(__file__).resolve().parents[1] / "contracts" / "fx_basket_oracle.py"
    spec = importlib.util.spec_from_file_location("fx_basket_oracle_contract", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod, state


def new_contract(mod):
    c = mod.FXBasketOracle()
    c.snapshots = {}
    c.sealed_dates = []
    return c


def test_parse_decimal_to_e8_exact_and_rounding():
    mod, _ = load_module()
    assert mod.parse_decimal_to_e8("1.0935") == 109_350_000
    assert mod.parse_decimal_to_e8("0.83730") == 83_730_000
    assert mod.parse_decimal_to_e8("174.22") == 17_422_000_000
    assert mod.parse_decimal_to_e8("1.000000005") == 100_000_001
    with raises(ValueError):
        mod.parse_decimal_to_e8("0")
    with raises(ValueError):
        mod.parse_decimal_to_e8("-1.5")
    with raises(ValueError):
        mod.parse_decimal_to_e8("1.2e3")


def test_dual_source_seal_and_digest_determinism():
    mod, _ = load_module()
    c = new_contract(mod)
    sealed = c.seal_latest_ecb_snapshot()
    assert sealed == "2026-11-25"
    snap = c.get_snapshot("2026-11-25")
    assert snap["max_divergence_ppm"] == 0
    assert snap["rates_e8"]["USD"] == 109_350_000
    assert snap["rates_e8"]["EUR"] == 100_000_000
    assert len(snap["snapshot_digest"]) == 64
    assert c.get_overview()["snapshot_count"] == 1


def test_duplicate_date_rejected():
    mod, _ = load_module()
    c = new_contract(mod)
    c.seal_latest_ecb_snapshot()
    with raises(ValueError):
        c.seal_latest_ecb_snapshot()


def test_dual_source_date_mismatch_fails_closed():
    mismatched_ff = json.loads(SAMPLE_FF_LATEST)
    mismatched_ff["date"] = "2026-11-24"
    mod, _ = load_module(ff_body=json.dumps(mismatched_ff))
    c = new_contract(mod)
    with raises(ValueError):
        c.seal_latest_ecb_snapshot()


def test_dual_source_rate_divergence_fails_closed():
    divergent_ff = json.loads(SAMPLE_FF_LATEST)
    divergent_ff["rates"]["USD"] = 1.1050  # > 100 ppm divergence
    mod, _ = load_module(ff_body=json.dumps(divergent_ff))
    c = new_contract(mod)
    with raises(ValueError):
        c.seal_latest_ecb_snapshot()


def test_monotonic_latest_guard_blocks_stale_daily_seal():
    mod, state = load_module()
    c = new_contract(mod)
    c.seal_latest_ecb_snapshot()  # 2026-11-25
    state["ecb_body"] = SAMPLE_ECB_XML.replace("2026-11-25", "2026-11-20")
    older_ff = json.loads(SAMPLE_FF_LATEST)
    older_ff["date"] = "2026-11-20"
    state["ff_body"] = json.dumps(older_ff)
    with raises(ValueError):
        c.seal_latest_ecb_snapshot()


def test_http_failure_fails_closed():
    mod, _ = load_module(ecb_status=503)
    c = new_contract(mod)
    with raises(ValueError):
        c.seal_latest_ecb_snapshot()


def test_cross_rate_conversion_exact_integer_math():
    mod, _ = load_module()
    c = new_contract(mod)
    c.seal_latest_ecb_snapshot()
    # Convert 100.00 USD (10_000_000_000) to GBP: 100 * 0.8373 / 1.0935 = 76.57064472 GBP
    res = c.convert_amount("2026-11-25", 10_000_000_000, "USD", "GBP")
    assert res["converted_amount_e8"] == 7_657_064_472
    assert res["cross_rate_e8"] == 76_570_645
    with raises(ValueError):
        c.convert_amount("2026-11-25", -1, "USD", "GBP")
    with raises(ValueError):
        c.convert_amount("2026-11-25", 100, "USD", "ZZZ")


def test_basket_valuation_exact_multi_currency():
    mod, _ = load_module()
    c = new_contract(mod)
    c.seal_latest_ecb_snapshot()
    # 100 EUR + 109.35 USD (= 100 EUR) => 200 EUR in CHF (= 200 * 0.9085 = 181.70 CHF)
    holdings = json.dumps({"EUR": 10_000_000_000, "USD": 10_935_000_000})
    val = c.price_basket_in("2026-11-25", holdings, "CHF")
    assert val["legs"] == 2
    assert val["total_value_e8"] == 18_170_000_000
    with raises(ValueError):
        c.price_basket_in("2026-11-25", "{}", "CHF")


def test_historical_seal_and_signed_pair_drift_bps():
    mod, _ = load_module()
    c = new_contract(mod)
    d1 = c.seal_historical_snapshot("2025-01-15")
    d2 = c.seal_latest_ecb_snapshot()
    assert d1 == "2025-01-15"
    assert d2 == "2026-11-25"
    assert c.get_overview()["latest_date"] == "2026-11-25"

    # EUR/USD moved from 1.0300 to 1.0935 -> +617 bps
    drift = c.get_pair_drift_bps("2025-01-15", "2026-11-25", "EUR", "USD")
    assert drift["drift_bps"] == 617
    # Reverse direction should be negative
    rev = c.get_pair_drift_bps("2026-11-25", "2025-01-15", "EUR", "USD")
    assert rev["drift_bps"] == -581


def test_invalid_date_rejected():
    mod, _ = load_module()
    c = new_contract(mod)
    with raises(ValueError):
        c.seal_historical_snapshot("1995-01-01")
    with raises(ValueError):
        c.seal_historical_snapshot("2026/11/25")


if __name__ == "__main__":
    passed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"PASS {name}")
            passed += 1
    print(f"\nAll {passed} FXBasketOracle tests passed.")
