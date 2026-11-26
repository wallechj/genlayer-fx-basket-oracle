# FXBasketOracle — Dual-Source Consensus FX Cross-Rate & Basket Primitive for GenLayer

`FXBasketOracle` is a standalone, reusable **GenLayer Intelligent Contract** primitive that seals official European Central Bank (ECB) reference exchange rates on-chain via **dual-source multi-validator consensus** and exposes deterministic `1e8` fixed-point integer arithmetic for cross-currency conversion, multi-currency treasury basket valuation, and historical drift measurement.

Built for DeFi vaults, multi-currency DAO treasuries, cross-border payroll, and escrow contracts that need auditable fiat FX benchmarks without trusting a centralized relayer or floating-point math.

---

## Why Dual-Source `strict_eq` Consensus (No LLM Required)

Unlike subjective adjudication contracts, FX reference benchmarks are structured numerical feeds. `FXBasketOracle` deliberately uses **`gl.eq_principle.strict_eq` only** (zero LLM nondeterminism) combined with independent cross-source verification inside every validator:

1. **Independent Dual-Source Fetch (`seal_latest_ecb_snapshot`)**:
   - Source A: Official ECB Euro foreign exchange reference rates XML (`https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml`)
   - Source B: Frankfurter ECB JSON mirror (`https://api.frankfurter.dev/v1/latest?base=EUR&symbols=AUD,CAD,CHF,GBP,JPY,USD`)
2. **Integer Cross-Verification**:
   - Both sources must agree on the exact ISO `effective_date` (`YYYY-MM-DD`).
   - Every tracked currency (`AUD`, `CAD`, `CHF`, `GBP`, `JPY`, `USD`) is parsed directly from decimal text into **`1e8` fixed-point integers** (no binary float conversion).
   - Divergence between Source A and Source B must be `<= 100 ppm` (1 basis point / `0.01%`) across all currencies; otherwise execution reverts.
3. **Immutable Monotonic Storage**:
   - Sealed snapshots are keyed by `effective_date`, hashed with SHA-256 (`snapshot_digest`), and cannot be overwritten (`duplicate date` reverts).
   - Live sealing enforces a monotonic date guard (`eff_date >= latest_date`) so stale feeds cannot roll back the latest pointer.
4. **Historical Backfill (`seal_historical_snapshot`)**:
   - Seals archived ECB TARGET business dates via Frankfurter under `gl.eq_principle.strict_eq` without mutating existing snapshots, enabling multi-date FX drift queries.

---

## Live GenLayer StudioNet Deployment & Verification

Deployed and verified live on **GenLayer StudioNet (Chain ID `61999`)**:

| Field | Value |
| --- | --- |
| **Contract Address** | `0xC7aC6f297E11037CF6C2487524C79d0C911EC5FF` |
| **Deployer** | `0x8c3c935021346ea3683a5Fc032533978E79c98AE` |
| **Runner Pin** | `py-genlayer:1jb45aa8ynh2a9c9xn3b7qqh8sm5q93hwfp7jqmwsfhh8jpz09h6` |
| **Deploy TX** | `0x0d075cd6d0ea1bce5941d9f5a0e065ea43198ee61638e0e288d3d391cc6c4acb` (`MAJORITY_AGREE`, `SUCCESS`) |

### Verified Live Consensus Transactions

| Step | Method | Result | Transaction Hash |
| --- | --- | --- | --- |
| Historical backfill | `seal_historical_snapshot("2025-01-15")` | `MAJORITY_AGREE` / `SUCCESS` | `0xce7d6b14d9855103d63f27172c293244421d24ba514abc4432ec6d780f26a579` |
| Dual-source live seal | `seal_latest_ecb_snapshot()` | `MAJORITY_AGREE` / `SUCCESS` (`2026-11-25`, `max_divergence_ppm = 0`) | `0xa86f9915acd857dea171080d77ddc83914dced659191c8cbed2b14880af90fcc` |
| Duplicate-date guard (negative test) | `seal_latest_ecb_snapshot()` (2nd call) | `MAJORITY_AGREE` / `ERROR` (`ValueError: Snapshot for 2026-11-25 is already sealed`) | `0xd7db009c8f93f7cd467b6731cdd45fd104ce736e1fd10baa00afd7813b78b689` |

### Verified Live Read Outputs (StudioNet)

- **Sealed Snapshot (`2026-11-25`)**:
  - `verification_mode`: `DUAL_SOURCE_ECB_XML_AND_FRANKFURTER`
  - `max_divergence_ppm`: `0`
  - `snapshot_digest`: `770c6b2674b012a83f82e69f8435f043a6919912845e5007360c0cb733104553`
  - `rates_e8`: `EUR=100000000`, `USD=109350000`, `GBP=83730000`, `CHF=90850000`, `JPY=17422000000`, `CAD=155910000`, `AUD=166440000`
- **`convert_amount("2026-11-25", 10000000000, "USD", "GBP")`** (100.00 USD -> GBP):
  - `cross_rate_e8`: `76570645` (`0.76570645` GBP/USD)
  - `converted_amount_e8`: `7657064472` (`76.57064472` GBP)
- **`price_basket_in("2026-11-25", '{"EUR":10000000000,"USD":10000000000,"GBP":5000000000}', "CHF")`**:
  - `total_value_e8`: `22818360889` (`228.18360889` CHF across 3 legs: `90.85` + `54.25176161` + `83.08184728`)
- **`get_pair_drift_bps("2025-01-15", "2026-11-25", "EUR", "USD")`**:
  - `rate_a_e8`: `103000000` (`1.0300`) -> `rate_b_e8`: `109350000` (`1.0935`)
  - `drift_bps`: `+617` (`+6.17%`)

---

## Contract API

### Write Methods (Consensus)
- `seal_latest_ecb_snapshot() -> str` — Fetches ECB daily XML and Frankfurter JSON independently, verifies date identity and `<= 1 bp` parity, seals the snapshot under `strict_eq`, and returns `effective_date`.
- `seal_historical_snapshot(iso_date: str) -> str` — Seals an archived ECB business date via Frankfurter under `strict_eq`. Reverts if already sealed or out of ECB coverage (`1999–2100`).

### View Methods (Deterministic Pure Integer Math)
- `get_overview() -> dict` — Contract owner, `latest_date`, `snapshot_count`, `supported_currencies`, `scale_factor` (`100_000_000`).
- `get_snapshot(effective_date: str) -> dict` — Returns the sealed snapshot record (or latest snapshot if `effective_date` is empty).
- `list_sealed_dates() -> list[str]` — Lists all sealed `YYYY-MM-DD` keys in insertion order.
- `convert_amount(effective_date: str, amount_e8: int, from_currency: str, to_currency: str) -> dict` — Exact round-half-up integer cross-rate conversion via EUR pivot.
- `price_basket_in(effective_date: str, holdings_json: str, target_currency: str) -> dict` — Values a multi-currency holdings map (`{"EUR": ..., "USD": ...}`) into `target_currency` with per-leg breakdown.
- `get_pair_drift_bps(date_a: str, date_b: str, base_currency: str, quote_currency: str) -> dict` — Computes signed basis-point drift between two sealed snapshots (`10_000 bps = 100%`).

---

## Fixed-Point Arithmetic Formulas

All rates and amounts are represented in `SCALE_E8 = 100_000_000` (`1.0 = 10^8`):

- Cross rate (`from` -> `to`) via EUR pivot:
  $$\text{cross\_rate\_e8} = \left\lfloor \frac{r_{\text{to}} \cdot 10^8 + \lfloor r_{\text{from}}/2 \rfloor}{r_{\text{from}}} \right\rfloor$$
- Converted amount:
  $$\text{converted\_e8} = \left\lfloor \frac{\text{amount\_e8} \cdot r_{\text{to}} + \lfloor r_{\text{from}}/2 \rfloor}{r_{\text{from}}} \right\rfloor$$
- Signed basis-point drift (half away from zero):
  $$\text{drift\_bps} = \text{sign}(\Delta) \cdot \left\lfloor \frac{|\Delta| \cdot 10{,}000 + \lfloor r_A / 2 \rfloor}{r_A} \right\rfloor, \quad \Delta = r_B - r_A$$

---

## Repository Layout & Running Local Tests

```text
genlayer-fx-basket-oracle/
├── contracts/
│   └── fx_basket_oracle.py       # GenLayer Intelligent Contract
├── tests/
│   └── test_fx_basket_oracle.py  # 11 deterministic unit & negative-case tests
├── LICENSE                       # MIT
└── README.md
```

Run the zero-dependency test suite locally with Python 3 (also pytest-compatible):

```bash
python3 tests/test_fx_basket_oracle.py
```

Covers: exact decimal-to-`1e8` parsing & rounding, ECB XML + Frankfurter JSON parsing, dual-source parity pass/fail (`> 1 bp` rejection and date-mismatch rejection), cross-rate conversion accuracy, multi-currency basket valuation, signed positive/negative drift math, duplicate-date revert, and monotonic stale-date guard.

---

## Scope & Limitations

- **Indicative Daily Benchmark, Not Real-Time Quotes**: ECB Euro foreign exchange reference rates are published once per TARGET business day (~16:00 CET) for informational/accounting settlement; they are not executable sub-second spot orderbook prices.
- **Currency Coverage**: Intentionally scoped to the 7 major liquid currencies (`EUR`, `USD`, `GBP`, `CHF`, `JPY`, `CAD`, `AUD`) to keep payloads compact and deterministic across validators.
- **Historical Mode Source**: ECB's `eurofxref-daily.xml` only serves the latest business day; therefore `seal_historical_snapshot` relies on Frankfurter's ECB archive (tagged explicitly as `HISTORICAL_FRANKFURTER_ECB_ARCHIVE` in the snapshot record so downstream consumers can distinguish it from `DUAL_SOURCE_ECB_XML_AND_FRANKFURTER`).

## License

MIT — see [LICENSE](./LICENSE).
