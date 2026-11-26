# { "Depends": "py-genlayer:1jb45aa8ynh2a9c9xn3b7qqh8sm5q93hwfp7jqmwsfhh8jpz09h6" }

from genlayer import *
import hashlib
import json
import re
import typing

SCALE_E8 = 100_000_000
TRACKED_CURRENCIES = ("AUD", "CAD", "CHF", "GBP", "JPY", "USD")
ALL_SUPPORTED_CURRENCIES = ("EUR",) + TRACKED_CURRENCIES
MAX_SOURCE_DIVERGENCE_PPM = 100  # 1 basis point (0.01%)

ECB_DAILY_XML_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"
FRANKFURTER_BASE_URL = "https://api.frankfurter.dev/v1"


def canonical_json(data: typing.Any) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def parse_decimal_to_e8(raw_value: typing.Any) -> int:
    """Parse a positive decimal number string/number into exact 1e8 integer units without float drift."""
    text = str(raw_value).strip()
    if not re.match(r"^\d+(?:\.\d+)?$", text):
        raise ValueError(f"Invalid positive decimal value: {raw_value}")
    parts = text.split(".")
    whole = int(parts[0])
    frac = parts[1] if len(parts) == 2 else ""
    if len(frac) > 8:
        # Round half-up at the 9th fractional digit purely in integer math
        ninth = int(frac[8])
        frac_int = int(frac[:8]) + (1 if ninth >= 5 else 0)
    else:
        frac_int = int(frac.ljust(8, "0"))
    result = whole * SCALE_E8 + frac_int
    if result <= 0:
        raise ValueError(f"Rate must be strictly positive: {raw_value}")
    return result


def validate_iso_date(date_str: str) -> str:
    cleaned = date_str.strip()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", cleaned):
        raise ValueError(f"Invalid ISO date format (expected YYYY-MM-DD): {date_str}")
    year, month, day = int(cleaned[0:4]), int(cleaned[5:7]), int(cleaned[8:10])
    if year < 1999 or year > 2100 or month < 1 or month > 12 or day < 1 or day > 31:
        raise ValueError(f"Date out of valid ECB coverage range: {date_str}")
    return cleaned


def parse_ecb_daily_xml(xml_text: str) -> dict:
    """Parse official ECB eurofxref-daily.xml into canonical integer 1e8 rates keyed by ISO currency."""
    date_match = re.search(r"<Cube\s+time=['\"](\d{4}-\d{2}-\d{2})['\"]", xml_text)
    if not date_match:
        raise ValueError("ECB XML missing effective <Cube time='YYYY-MM-DD'> element")
    effective_date = validate_iso_date(date_match.group(1))

    rates: dict = {"EUR": SCALE_E8}
    for m in re.finditer(
        r"<Cube\s+currency=['\"]([A-Z]{3})['\"]\s+rate=['\"]([0-9.]+)['\"]\s*/?>",
        xml_text,
    ):
        ccy, rate_str = m.group(1), m.group(2)
        if ccy in TRACKED_CURRENCIES:
            rates[ccy] = parse_decimal_to_e8(rate_str)

    missing = [c for c in TRACKED_CURRENCIES if c not in rates]
    if missing:
        raise ValueError(f"ECB XML missing tracked currencies: {','.join(missing)}")

    return {
        "effective_date": effective_date,
        "base": "EUR",
        "rates_e8": {c: rates[c] for c in ALL_SUPPORTED_CURRENCIES},
    }


def parse_frankfurter_json(raw_json: str) -> dict:
    """Parse Frankfurter ECB API JSON response into canonical integer 1e8 rates."""
    try:
        payload = json.loads(raw_json)
    except Exception as exc:
        raise ValueError(f"Frankfurter payload is not valid JSON: {type(exc).__name__}")

    if not isinstance(payload, dict):
        raise ValueError("Frankfurter payload must be a JSON object")
    if str(payload.get("base", "")).upper() != "EUR":
        raise ValueError("Frankfurter payload base currency must be EUR")

    effective_date = validate_iso_date(str(payload.get("date", "")))
    raw_rates = payload.get("rates")
    if not isinstance(raw_rates, dict):
        raise ValueError("Frankfurter payload missing rates object")

    rates: dict = {"EUR": SCALE_E8}
    for ccy in TRACKED_CURRENCIES:
        if ccy not in raw_rates:
            raise ValueError(f"Frankfurter payload missing tracked currency: {ccy}")
        rates[ccy] = parse_decimal_to_e8(raw_rates[ccy])

    return {
        "effective_date": effective_date,
        "base": "EUR",
        "rates_e8": {c: rates[c] for c in ALL_SUPPORTED_CURRENCIES},
    }


def cross_verify_dual_sources(ecb_obs: dict, frankfurter_obs: dict) -> dict:
    """Verify date identity and <= 1 bp integer parity between ECB XML and Frankfurter JSON."""
    if ecb_obs["effective_date"] != frankfurter_obs["effective_date"]:
        raise ValueError(
            f"Dual-source date mismatch: ecb={ecb_obs['effective_date']} vs frankfurter={frankfurter_obs['effective_date']}"
        )

    max_divergence_ppm = 0
    for ccy in TRACKED_CURRENCIES:
        r_ecb = ecb_obs["rates_e8"][ccy]
        r_ff = frankfurter_obs["rates_e8"][ccy]
        diff = abs(r_ecb - r_ff)
        ppm = (diff * 1_000_000) // r_ecb
        if ppm > max_divergence_ppm:
            max_divergence_ppm = ppm
        if ppm > MAX_SOURCE_DIVERGENCE_PPM:
            raise ValueError(
                f"Dual-source rate divergence for {ccy}: {ppm} ppm exceeds {MAX_SOURCE_DIVERGENCE_PPM} ppm"
            )

    record = {
        "effective_date": ecb_obs["effective_date"],
        "base": "EUR",
        "verification_mode": "DUAL_SOURCE_ECB_XML_AND_FRANKFURTER",
        "max_divergence_ppm": max_divergence_ppm,
        "rates_e8": ecb_obs["rates_e8"],
        "sources": [
            ECB_DAILY_XML_URL,
            f"{FRANKFURTER_BASE_URL}/latest?base=EUR&symbols={','.join(TRACKED_CURRENCIES)}",
        ],
    }
    record["snapshot_digest"] = sha256_hex(canonical_json(record))
    return record


def compute_cross_conversion(rates_e8: dict, amount_e8: int, from_ccy: str, to_ccy: str) -> dict:
    """Exact integer fixed-point cross-rate conversion via EUR pivot (round half-up)."""
    src = from_ccy.strip().upper()
    dst = to_ccy.strip().upper()
    if src not in rates_e8 or dst not in rates_e8:
        raise ValueError(f"Unsupported currency pair: {src}/{dst}")
    if amount_e8 < 0:
        raise ValueError("amount_e8 must be non-negative")

    src_rate = int(rates_e8[src])
    dst_rate = int(rates_e8[dst])
    # Cross rate (to per 1 from) in 1e8 = round(dst_rate * SCALE_E8 / src_rate)
    cross_rate_e8 = (dst_rate * SCALE_E8 + src_rate // 2) // src_rate
    # Converted amount = round(amount_e8 * dst_rate / src_rate)
    converted_e8 = (amount_e8 * dst_rate + src_rate // 2) // src_rate

    return {
        "from_currency": src,
        "to_currency": dst,
        "input_amount_e8": amount_e8,
        "cross_rate_e8": cross_rate_e8,
        "converted_amount_e8": converted_e8,
    }


def compute_basket_valuation(rates_e8: dict, holdings: dict, target_ccy: str) -> dict:
    """Value a multi-currency treasury basket into target_ccy using exact 1e8 integer math."""
    dst = target_ccy.strip().upper()
    if dst not in rates_e8:
        raise ValueError(f"Unsupported target currency: {dst}")
    if not isinstance(holdings, dict) or len(holdings) == 0:
        raise ValueError("holdings must be a non-empty JSON object mapping currency -> amount_e8")

    dst_rate = int(rates_e8[dst])
    total_eur_numerator_lcm_terms = []
    breakdown = []
    total_target_e8 = 0

    for raw_ccy in sorted(holdings.keys()):
        ccy = str(raw_ccy).strip().upper()
        if ccy not in rates_e8:
            raise ValueError(f"Unsupported basket currency: {ccy}")
        amt_e8 = int(holdings[raw_ccy])
        if amt_e8 < 0:
            raise ValueError(f"Negative holding not allowed for {ccy}")
        src_rate = int(rates_e8[ccy])
        leg_target_e8 = (amt_e8 * dst_rate + src_rate // 2) // src_rate
        total_target_e8 += leg_target_e8
        total_eur_numerator_lcm_terms.append(ccy)
        breakdown.append(
            {
                "currency": ccy,
                "holding_e8": amt_e8,
                "target_value_e8": leg_target_e8,
            }
        )

    return {
        "target_currency": dst,
        "legs": len(total_eur_numerator_lcm_terms),
        "total_value_e8": total_target_e8,
        "breakdown": breakdown,
    }


def compute_pair_drift_bps(
    rates_a: dict,
    rates_b: dict,
    base_ccy: str,
    quote_ccy: str,
) -> dict:
    """Compute signed basis-point drift of base_ccy/quote_ccy from snapshot A to snapshot B."""
    b_ccy = base_ccy.strip().upper()
    q_ccy = quote_ccy.strip().upper()
    if b_ccy not in rates_a or q_ccy not in rates_a:
        raise ValueError(f"Unsupported currency pair: {b_ccy}/{q_ccy}")

    rate_a = (int(rates_a[q_ccy]) * SCALE_E8 + int(rates_a[b_ccy]) // 2) // int(rates_a[b_ccy])
    rate_b = (int(rates_b[q_ccy]) * SCALE_E8 + int(rates_b[b_ccy]) // 2) // int(rates_b[b_ccy])
    delta = rate_b - rate_a
    # Signed rounding half away from zero to integer basis points (10_000 bps = 100%)
    if delta >= 0:
        drift_bps = (delta * 10_000 + rate_a // 2) // rate_a
    else:
        drift_bps = -(((-delta) * 10_000 + rate_a // 2) // rate_a)

    return {
        "pair": f"{b_ccy}/{q_ccy}",
        "rate_a_e8": rate_a,
        "rate_b_e8": rate_b,
        "drift_bps": drift_bps,
    }


class FXBasketOracle(gl.Contract):
    """
    Multi-Source Consensus FX Cross-Rate & Fixed-Point Currency Basket Oracle Primitive.

    - Dual-source live sealing (`seal_latest_ecb_snapshot`): independent validators fetch both
      official ECB XML and Frankfurter JSON, verify date equality and <= 1 bp parity, and seal
      an immutable 1e8 fixed-point snapshot under `gl.eq_principle.strict_eq`.
    - Historical backfill sealing (`seal_historical_snapshot`): seals archived ECB dates from
      Frankfurter under `strict_eq` without overwriting existing snapshots.
    - Pure integer fixed-point consumer primitives: `convert_amount`, `price_basket_in`, and
      `get_pair_drift_bps` for DeFi vaults, payroll, and treasury contracts.
    """

    owner: Address
    latest_date: str
    snapshot_count: u256
    snapshots: TreeMap[str, str]
    sealed_dates: DynArray[str]

    def __init__(self):
        self.owner = gl.message.sender_address
        self.latest_date = ""
        self.snapshot_count = u256(0)

    @gl.public.write
    def seal_latest_ecb_snapshot(self) -> str:
        """Fetch official ECB daily XML and Frankfurter JSON independently, cross-verify, and seal."""
        ff_url = f"{FRANKFURTER_BASE_URL}/latest?base=EUR&symbols={','.join(TRACKED_CURRENCIES)}"

        def fetch_and_cross_verify() -> str:
            ecb_resp = gl.nondet.web.get(ECB_DAILY_XML_URL)
            ecb_status = getattr(ecb_resp, "status", getattr(ecb_resp, "status_code", 0))
            if ecb_status != 200:
                raise ValueError(f"ECB daily XML fetch failed with HTTP {ecb_status}")
            ecb_raw = ecb_resp.body
            ecb_text = ecb_raw.decode("utf-8") if isinstance(ecb_raw, (bytes, bytearray)) else str(ecb_raw)

            ff_resp = gl.nondet.web.get(ff_url)
            ff_status = getattr(ff_resp, "status", getattr(ff_resp, "status_code", 0))
            if ff_status != 200:
                raise ValueError(f"Frankfurter API fetch failed with HTTP {ff_status}")
            ff_raw = ff_resp.body
            ff_text = ff_raw.decode("utf-8") if isinstance(ff_raw, (bytes, bytearray)) else str(ff_raw)

            ecb_obs = parse_ecb_daily_xml(ecb_text)
            ff_obs = parse_frankfurter_json(ff_text)
            verified = cross_verify_dual_sources(ecb_obs, ff_obs)
            return canonical_json(verified)

        verified_json = gl.eq_principle.strict_eq(fetch_and_cross_verify)
        record = json.loads(verified_json)
        eff_date = record["effective_date"]

        if self.snapshots.get(eff_date, ""):
            raise ValueError(f"Snapshot for {eff_date} is already sealed")
        if self.latest_date and eff_date < self.latest_date:
            raise ValueError(
                f"Monotonic guard: cannot seal stale date {eff_date} older than latest {self.latest_date}"
            )

        record["sealed_by"] = str(gl.message.sender_address)
        self.snapshots[eff_date] = canonical_json(record)
        self.sealed_dates.append(eff_date)
        self.latest_date = eff_date
        self.snapshot_count = u256(int(self.snapshot_count) + 1)
        return eff_date

    @gl.public.write
    def seal_historical_snapshot(self, iso_date: str) -> str:
        """Seal an archived ECB reference date from Frankfurter under strict multi-validator consensus."""
        target_date = validate_iso_date(iso_date)
        if self.snapshots.get(target_date, ""):
            raise ValueError(f"Snapshot for {target_date} is already sealed")

        ff_url = f"{FRANKFURTER_BASE_URL}/{target_date}?base=EUR&symbols={','.join(TRACKED_CURRENCIES)}"

        def fetch_historical() -> str:
            resp = gl.nondet.web.get(ff_url)
            status = getattr(resp, "status", getattr(resp, "status_code", 0))
            if status != 200:
                raise ValueError(f"Frankfurter historical fetch failed with HTTP {status}")
            raw = resp.body
            text = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw)
            parsed = parse_frankfurter_json(text)
            record = {
                "effective_date": parsed["effective_date"],
                "requested_date": target_date,
                "base": "EUR",
                "verification_mode": "HISTORICAL_FRANKFURTER_ECB_ARCHIVE",
                "max_divergence_ppm": 0,
                "rates_e8": parsed["rates_e8"],
                "sources": [ff_url],
            }
            record["snapshot_digest"] = sha256_hex(canonical_json(record))
            return canonical_json(record)

        verified_json = gl.eq_principle.strict_eq(fetch_historical)
        record = json.loads(verified_json)
        eff_date = record["effective_date"]

        if self.snapshots.get(eff_date, ""):
            raise ValueError(f"Resolved ECB business date {eff_date} is already sealed")

        record["sealed_by"] = str(gl.message.sender_address)
        self.snapshots[eff_date] = canonical_json(record)
        self.sealed_dates.append(eff_date)
        if not self.latest_date or eff_date > self.latest_date:
            self.latest_date = eff_date
        self.snapshot_count = u256(int(self.snapshot_count) + 1)
        return eff_date

    @gl.public.view
    def get_snapshot(self, effective_date: str) -> typing.Any:
        key = effective_date.strip() or self.latest_date
        raw = self.snapshots.get(key, "")
        return json.loads(raw) if raw else {}

    @gl.public.view
    def list_sealed_dates(self) -> typing.Any:
        return list(self.sealed_dates)

    @gl.public.view
    def get_overview(self) -> typing.Any:
        return {
            "owner": str(self.owner),
            "latest_date": self.latest_date,
            "snapshot_count": int(self.snapshot_count),
            "supported_currencies": list(ALL_SUPPORTED_CURRENCIES),
            "scale_factor": SCALE_E8,
        }

    @gl.public.view
    def convert_amount(
        self,
        effective_date: str,
        amount_e8: int,
        from_currency: str,
        to_currency: str,
    ) -> typing.Any:
        key = effective_date.strip() or self.latest_date
        raw = self.snapshots.get(key, "")
        if not raw:
            raise ValueError(f"No sealed snapshot for date: {key}")
        snap = json.loads(raw)
        result = compute_cross_conversion(snap["rates_e8"], int(amount_e8), from_currency, to_currency)
        result["effective_date"] = snap["effective_date"]
        result["snapshot_digest"] = snap["snapshot_digest"]
        return result

    @gl.public.view
    def price_basket_in(
        self,
        effective_date: str,
        holdings_json: str,
        target_currency: str,
    ) -> typing.Any:
        key = effective_date.strip() or self.latest_date
        raw = self.snapshots.get(key, "")
        if not raw:
            raise ValueError(f"No sealed snapshot for date: {key}")
        snap = json.loads(raw)
        try:
            holdings = json.loads(holdings_json)
        except Exception:
            raise ValueError("holdings_json must be valid JSON")
        result = compute_basket_valuation(snap["rates_e8"], holdings, target_currency)
        result["effective_date"] = snap["effective_date"]
        result["snapshot_digest"] = snap["snapshot_digest"]
        return result

    @gl.public.view
    def get_pair_drift_bps(
        self,
        date_a: str,
        date_b: str,
        base_currency: str,
        quote_currency: str,
    ) -> typing.Any:
        raw_a = self.snapshots.get(date_a.strip(), "")
        raw_b = self.snapshots.get(date_b.strip(), "")
        if not raw_a or not raw_b:
            raise ValueError("Both date_a and date_b must be sealed snapshots")
        snap_a = json.loads(raw_a)
        snap_b = json.loads(raw_b)
        result = compute_pair_drift_bps(
            snap_a["rates_e8"], snap_b["rates_e8"], base_currency, quote_currency
        )
        result["date_a"] = snap_a["effective_date"]
        result["date_b"] = snap_b["effective_date"]
        return result
