# EQTY on Base – community dashboard

Free, open-source data dashboard for the EQTY DAO.
Replaces the earlier Dune Analytics dashboard (Dune's free plan became view-only in 2026).

**How it works**

```
GitHub Actions (daily)  →  Coinbase CDP SQL API + public APIs + Base RPC  →  checks  →  JSON in site/data  →  GitHub Pages
```

Live: https://mdrx92.github.io/eqty-dashboard/ · mobile one-screen view: [/mini/](https://mdrx92.github.io/eqty-dashboard/mini/) · burn-to-post guestbook (testnet only): [/guestbook/](https://mdrx92.github.io/eqty-dashboard/guestbook/). How every figure is made is explained in the *Methodology* section at the bottom of the dashboard.

- `queries/` – SQL for the CDP SQL API (ClickHouse dialect). See `queries/README.md` for notes and gotchas.
- `scripts/update.py` – the daily run: runs the queries and writes `site/data/*.json`, then the blocks below. Each block is isolated: if one fails, the rest is still updated and a red banner names what failed (`site/data/meta.json`).
- `scripts/market.py` – swaps, price, buy/sell volume, trade sizes, trader leaderboard; calls `scripts/whales.py` for large transfers.
- `scripts/performance.py` – price performance from on-chain daily closes, and exact Uniswap quotes (V4Quoter) for the price impact of one trade. Test: `python tests/test_performance.py`.
- `scripts/lp.py` – the EQTY DAO's liquidity position in the main pool, read on-chain (position, fees earned since the deposit, comparison with holding). Test: `python tests/test_lp_fees.py`.
- `scripts/labels.py` – wallet labels: `labels.csv` + automatic contract detection + a heuristic for automated traders.
- `scripts/gate.py` – Gate.io EQTY/USDT trades and daily candles from Gate's public API (no key). Gate only serves individual trades for ~30 days, so they are stored in `data/gate_trades/` (one CSV per month) and fetched incrementally each day. Test offline with `python tests/test_gate.py`.
- `scripts/gate_depth.py` – one snapshot per day of Gate's public EQTY/USDT order book (spread, depth within ±1–10%, one trade of $100–$5k), stored in `data/gate_depth.csv`; runs inside the daily update. Test offline with `python tests/test_gate_depth.py`.
- `site/` – the static dashboard (plain HTML, own SVG charts, no libraries, no build step).
- `contracts/` – the guestbook contract (Foundry), Base Sepolia only; see `contracts/REVIEW.md`.
- `tests/check_site.py` – runs before anything is published: data present and plausible, JavaScript syntax, and a render test of the dashboard and the mini view with the real data.
- `pools.csv` – all EQTY pools on Uniswap v4 (spam pools with 88–99.5% fee are excluded).
- `labels.csv` – known contract/exchange addresses. **Add labels via pull request.**

**Run it yourself**

1. Create a free CDP Secret API key (portal.cdp.coinbase.com → API Keys) with no account permissions.
2. Add repository secrets `CDP_API_KEY_ID` and `CDP_API_KEY_SECRET`.
3. Settings → Pages → Source: *GitHub Actions*.
4. Actions → *Update dashboard* → *Run workflow*.

Locally: `pip install -r requirements.txt`, export both variables, `python scripts/update.py`, then open `site/index.html` via a local web server. Before pushing: `python tests/check_site.py` (needs Node.js) and the other `tests/test_*.py`.

**Cost:** free. CDP gives 1,000 free queries per month; one daily run uses about 13–14 (see `queries/README.md`). Gate.io, GeckoTerminal, CoinGecko and the public Base RPC need no key.

**Workflows:** `update.yml` (daily at 05:17 UTC, GitHub often starts it later; also on pushes that change scripts or queries), `pages.yml` (website-only changes, no queries), `contracts.yml` (guestbook contract tests).

## Roadmap
- [x] Supply, top 50 holders, daily transfers
- [x] Holder growth (new / exited / total) and cohorts
- [x] Swaps: buy/sell volume, trade-size buckets (incremental storage + monthly backfill)
- [x] Price (USD/EUR) via GeckoTerminal + on-chain history
- [x] Price performance (1/7/30 days) from on-chain closes; exact price impact on Uniswap
- [x] Whale transfers and most active senders
- [x] Gate.io trades (buy/sell) and volume since listing
- [x] Gate.io order book depth snapshots (daily)
- [x] Holder distribution, wallet types, top-50 by wallet type, supply and market cap
- [x] EQTY DAO liquidity position (Uniswap LP) read on-chain
- [x] Methodology section and checks before publishing
- [ ] Deposits to the Gate.io hot wallet
- [ ] Ownables ecosystem (Anchor / Redeem) once deployed on Base mainnet
