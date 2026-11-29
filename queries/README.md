# CDP SQL queries

All queries run on the Coinbase CDP SQL API (`base.events`, ClickHouse dialect). The scripts in `../scripts/` fill in placeholders, run them and post-process the results. The comment at the top of each file explains what it returns.

| File | Runs | What |
|---|---|---|
| `01_daily_transfers.sql` | daily | transfers per day, last 30 UTC calendar days (today partial) |
| `02_monthly_volume.sql` | daily | transfers and volume per month, last 12 months + current month |
| `03_supply.sql` | daily | minted − burned from Transfer events |
| `04_top_holders.sql` | daily | top 50 holders + total number of holders (balance > 0.0001 EQTY) |
| `05_holder_metrics.sql` | daily | cohort year × lifecycle (Active / Steady / Inactive 90d–1yr / Inactive >1yr) |
| `06_holder_growth.sql` | daily | new / exited / total holders per day |
| `07_swaps.sql` | daily, incremental (from yesterday); monthly backfill | raw swaps → `data/swaps/YYYY-MM.csv` (dedup on tx + log_index) |
| `08_large_transfers.sql` | daily (`whales.py`) | large-transfer candidates ≥ 100k EQTY, no mints/burns, no PoolManager transactions |
| `09_eth_usd_daily.sql` | daily, incremental | daily average ETH/USD from the Uniswap v3 WETH/USDC 0.05% pool → `data/eth_usd.csv` |
| `10_holder_distribution.sql` | daily | wallets and EQTY per balance band |
| `11_wallet_types.sql` | new addresses only (`labels.py`) | which events an address emits → Safe / Coinbase Smart Wallet / DEX / contract; batches of 25, cached in `data/wallet_types.json` |
| `12_daily_close.sql` | daily, last 2 days again (`performance.py`) | closing price per UTC day: pool price after the last swap of the day, main pool + WETH/USDC → `data/daily_close.csv` |
| inline in `scripts/lp.py` | daily | ModifyLiquidity of the main pool (→ `data/lp_modliq.csv`) and the DAO's EQTY deposit |

About **13–14 queries per daily run** (plus wallet types when new addresses appear). CDP's free tier is 1,000 queries per month. Every push that changes `scripts/**`, `queries/**`, `labels.csv`, `pools.csv`, `requirements.txt` or `update.yml` starts a full run; add `[skip ci]` to the commit message to avoid that. Website-only changes (`site/**`, `tests/**`) are published without queries.

Not SQL: current price (GeckoTerminal), EUR rate (CoinGecko), Gate.io trades, candles and order book (Gate public API), LP position, fees and Uniswap quotes (public Base RPC: StateView, PositionManager, V4Quoter).

## CDP gotchas
- Event parameters live in `parameters` (a Map of Variants): `variantElement(parameters['value'], 'UInt256')`, `variantElement(parameters['from'], 'String')`, `variantElement(parameters['amount1'], 'Int256')`. uint160/uint128 (sqrtPriceX96, liquidity) are also read as `'UInt256'`.
- Addresses are lowercase.
- bytes32 values (e.g. the Uniswap v4 pool id) are raw bytes: filter with `parameters['id'] = unhex('…')`, display with `lower(hex(variantElement(parameters['id'], 'String')))`.
- `log_index` counts within a transaction, not within the block, so it cannot order swaps from different transactions in the same block. `transaction_index` is only in `base.transactions`, and joining that table exceeds the scan limit. Query 12 therefore orders the last block's swaps by the price chain (in `performance.py`).
- `base.transactions` has a `timestamp` column, not `block_timestamp`.
- `base.events` has an `action` column (added / removed on re-org); the queries do not filter on it yet (rare on Base).
- Not supported: `ROWS BETWEEN` frames, `lagInFrame`, `NOT IN` (use `NOT (x IN (…))`), `groupUniqArray(n)(…)`, `arrayStringConcat`.
- Supported: CTEs, `UNION ALL`, `row_number()` / `sum() OVER (PARTITION BY … ORDER BY …)`, `countIf` / `sumIf`, `multiIf`, `argMax`, `INNER JOIN` on CTEs.
- Scan limit (~140 GiB per query): never scan PoolManager events over the full history; up to ~3 months works, the scripts use 1 month (swaps) or 1 week (closes).
- At most 50,000 rows per result and a 30 s timeout. A `null` result means an empty list (handled in `cdp_client.py`).
- CDP can index swaps with some delay, so recent days are re-queried.

## Pools (`../pools.csv`)
19 EQTY pools on Uniswap v4, of which 13 are spam pools with an 88–99.5% fee (`include = 0`). Included (fee ≤ 1%): ETH/EQTY 0.3% (`b2f1…`, the main pool since 10 Oct 2025, all liquidity from the EQTY DAO), USDC/EQTY 0.3% (`8ac6…`), WETH, AERO, USDC 1% and 0.4%. EQTY is currency1 in all included pools; `eqty_amount` > 0 = buy, < 0 = sell.
