"""Price performance and price impact of one trade on Uniswap – measured, not estimated.

Price performance
  One price basis for every figure: the main ETH/EQTY pool price (EQTY in ETH) times
  ETH/USD from the Uniswap v3 WETH/USDC 0.05% pool on Base.
  - Closing price of a UTC day = the pool price right after the last swap of that day
    (query 12, sqrtPriceX96 from the Swap event). A pool price only changes through swaps,
    so a day without swaps keeps the previous close.
  - Current price = the live pool price (StateView.getSlot0) x the latest ETH/USD swap,
    both taken at refresh time; falls back to today's close if the node is unreachable.
  - Changes compare the current price with the close of the UTC day 1, 7 and 30 days
    before the refresh date. All dates are fixed when the data is made, not by the reader's clock.

Price impact on Uniswap
  Exact quotes from Uniswap's own V4Quoter (eth_call, nothing is sent) for one trade of
  $100 / $500 / $1,000 / $5,000 in the main pool, at refresh time. The price move after a
  trade (and the ±2% sizes) can only be derived from the pool's liquidity when the DAO's
  full-range position is the only liquidity in the pool; this is checked on-chain, and
  the move is cross-checked against the quotes. If either check fails, only the quotes are
  published and a warning goes to meta.json.

Output: site/data/performance.json. Closes are stored in data/daily_close.csv.
"""
import csv
import json
import math
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

from cdp_client import run_query
import lp as lpmod

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
OUT = ROOT / "site" / "data"
QUERIES = ROOT / "queries"
STORE = DATA / "daily_close.csv"
FIELDS = ["date", "eqty_sqrt", "eqty_last", "eth_sqrt", "eth_last"]

EQTY = "0xc71f37d9bf4c5d1e7fe4bccb97e6f30b11b37d29"
ZERO = "0x" + "0" * 40
# Uniswap v4 V4Quoter on Base (docs: developers.uniswap.org/docs/protocols/v4/deployments)
QUOTER = "0xe1a6c5803e3c44368b171bd680c7d32dfc92ca47"
STATE_VIEW = lpmod.STATE_VIEW
POOL = lpmod.POOL
# Pool key of the main pool; keccak256(abi.encode(key)) == POOL (checked when building this).
FEE_PIPS, TICK_SPACING = 3000, 60
FULL_RANGE = (-887220, 887220)
SIZES = [100, 500, 1000, 5000]
PERIODS = [1, 7, 30]
FIRST_WINDOW_DAYS = 45
REFRESH_DAYS = 2           # closes of the last 2 days are re-queried (swaps indexed late)
MOVE_TOLERANCE = 0.005      # quotes and liquidity math must agree within 0.5%
WARNINGS: list[str] = []


# ---------------------------------------------------------------- closes (CDP)
def read_store() -> dict:
    if not STORE.exists():
        return {}
    with open(STORE, newline="") as f:
        return {r["date"]: r for r in csv.DictReader(f)}


def sync_closes(today: date) -> dict:
    """Re-query the last REFRESH_DAYS days (late-indexed swaps), or backfill in weekly chunks."""
    rows = read_store()
    end = today + timedelta(days=1)
    if rows:
        start = date.fromisoformat(max(rows)) - timedelta(days=REFRESH_DAYS)
        ranges = [(start, end)]
    else:
        start = today - timedelta(days=FIRST_WINDOW_DAYS)
        ranges = [(start + timedelta(days=i), min(start + timedelta(days=i + 7), end))
                  for i in range(0, (end - start).days, 7)]
    tmpl = (QUERIES / "12_daily_close.sql").read_text()
    got, last_block = 0, defaultdict(list)
    for s, e in ranges:
        for r in run_query(tmpl.format(start=f"{s} 00:00:00", end=f"{e} 00:00:00")):
            d, k = str(r["date"])[:10], str(r["k"])
            if not r.get("sqrt_price"):
                continue
            if k == "eqty":
                key = (str(r.get("tx")), str(r.get("li")), str(r["sqrt_price"]))
                if all((str(x.get("tx")), str(x.get("li")), str(x["sqrt_price"])) != key for x in last_block[d]):
                    last_block[d].append(r)
            elif k == "eth":
                row = rows.setdefault(d, {"date": d})
                row["eth_sqrt"], row["eth_last"] = repr(float(r["sqrt_price"])), str(r.get("last_swap") or "")
                got += 1
    for d, swaps in last_block.items():
        final = last_swap(swaps, d)
        row = rows.setdefault(d, {"date": d})
        row["eqty_sqrt"], row["eqty_last"] = repr(float(final["sqrt_price"])), str(final.get("last_swap") or "")
        got += 1
    STORE.parent.mkdir(parents=True, exist_ok=True)
    with open(STORE, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows[d] for d in sorted(rows))
    print(f"[performance] closes: {got} values from {start}, {len(rows)} days stored", flush=True)
    return rows


def pre_swap_sqrt(sw: dict) -> float | None:
    """Pool sqrt price before a swap, from its post-swap price, output amount and liquidity.

    Full-range liquidity L: EQTY reserve y = L*sqrtP, ETH reserve x = L/sqrtP. The fee is taken from
    the input, so the output side is exact: a buy pays out amount1 EQTY (y_pre = y_post + out), a sell
    pays out amount0 ETH (x_pre = x_post + out). amount0/amount1 are the swapper's deltas.
    """
    sp, L = float(sw["sqrt_price"]) / 2 ** 96, float(sw.get("liquidity") or 0)
    a0, a1 = float(sw.get("amount0") or 0), float(sw.get("amount1") or 0)
    if L <= 0 or sp <= 0:
        return None
    if a1 > 0:
        return (sp + a1 / L) * 2 ** 96
    if a0 > 0:
        return 1 / (1 / sp + a0 / L) * 2 ** 96
    return None


def last_swap(swaps: list[dict], day: str) -> dict:
    """The last of several swaps in one block: the one whose post-swap price no other swap starts from."""
    if len(swaps) == 1:
        return swaps[0]
    pres = [pre_swap_sqrt(s) for s in swaps]
    close = lambda a, b: a is not None and abs(a / b - 1) < 1e-6
    final = [s for s in swaps
             if not any(j is not s and close(p, float(s["sqrt_price"])) for j, p in zip(swaps, pres))]
    if len(final) == 1:
        return final[0]
    WARNINGS.append(f"performance: close of {day} uncertain – {len(swaps)} swaps in the last block "
                    f"could not be ordered")
    return max(swaps, key=lambda s: float(s.get("li") or 0))


def eqty_in_eth(sqrt_x96: float) -> float:
    """sqrtPriceX96 of the main pool -> ETH per EQTY (price = EQTY per ETH, both 18 decimals)."""
    return 1 / (sqrt_x96 / 2 ** 96) ** 2


def eth_in_usd(sqrt_x96: float) -> float:
    """sqrtPriceX96 of WETH/USDC (token0 WETH 18, token1 USDC 6) -> USD per ETH."""
    return (sqrt_x96 / 2 ** 96) ** 2 * 1e12


def build_closes(rows: dict, through: date) -> dict:
    """date -> {eqty_eth, eth_usd, eqty_usd}; carries the last close over days without swaps."""
    out, eq, et = {}, None, None
    if not rows:
        return out
    d, gap = date.fromisoformat(min(rows)), 0
    while d <= through:
        r = rows.get(d.isoformat(), {})
        if r.get("eqty_sqrt"):
            eq = eqty_in_eth(float(r["eqty_sqrt"]))
        if r.get("eth_sqrt"):
            et, gap = eth_in_usd(float(r["eth_sqrt"])), 0
        else:
            gap += 1
        if gap > 1 and d < through:   # WETH/USDC trades every day; a missing day means missing data
            WARNINGS.append(f"performance: no ETH/USD close for {d}")
        if eq and et:
            out[d.isoformat()] = {"eqty_eth": eq, "eth_usd": et, "eqty_usd": eq * et}
        d += timedelta(days=1)
    return out


# ---------------------------------------------------------------- on-chain (RPC)
def eth_call(to: str, data: str) -> str:
    last = None
    for url in lpmod.RPCS:
        try:
            r = requests.post(url, json={"jsonrpc": "2.0", "id": 1, "method": "eth_call",
                                         "params": [{"to": to, "data": data}, "latest"]}, timeout=20).json()
            res = r.get("result")
            if res and res != "0x":
                return res
            last = r.get("error")
        except Exception as exc:
            last = exc
    raise RuntimeError(f"eth_call {data[:10]} to {to} failed: {last}")


def words(res: str) -> list[int]:
    return [int(res[2 + i:66 + i], 16) for i in range(0, len(res) - 2, 64)]


def w(n: int) -> str:
    return format(n % (1 << 256), "064x")


def quote_calldata(zero_for_one: bool, amount: int) -> str:
    """V4Quoter.quoteExactInputSingle(((c0,c1,fee,tickSpacing,hooks),zeroForOne,exactAmount,hookData))."""
    addr = lambda a: a[2:].rjust(64, "0")
    return ("0xaa9d21cb" + w(0x20)
            + addr(ZERO) + addr(EQTY) + w(FEE_PIPS) + w(TICK_SPACING) + addr(ZERO)
            + w(int(zero_for_one)) + w(amount) + w(0x100) + w(0))


def quote(zero_for_one: bool, amount: int) -> int:
    return words(eth_call(QUOTER, quote_calldata(zero_for_one, amount)))[0]


def pool_state() -> dict:
    s0 = words(eth_call(STATE_VIEW, "0xc815641c" + POOL))          # getSlot0
    liq = words(eth_call(STATE_VIEW, "0xfa6793d5" + POOL))[0]      # getLiquidity
    tick = s0[1] - (1 << 256) if s0[1] >= 1 << 255 else s0[1]
    return {"sqrt_x96": s0[0], "tick": tick, "protocol_fee": s0[2], "lp_fee": s0[3], "liquidity": liq}


def impact(state: dict, pos: dict | None, eth_usd: float) -> dict:
    sqrt_p = state["sqrt_x96"] / 2 ** 96
    eqty_usd = eth_usd / sqrt_p ** 2
    L = state["liquidity"]
    sole = bool(pos) and int(pos["L"]) == L and L > 0
    if not sole:
        WARNINGS.append("performance: the DAO position is not the only liquidity in the main pool – "
                        "price moves not published, only quotes")
    x, y = L / sqrt_p, L * sqrt_p                 # virtual reserves (raw units): ETH, EQTY
    # total swap fee per direction = protocol fee + LP fee on the rest (v4 ProtocolFeeLibrary)
    lp_fee = state["lp_fee"]
    pf_buy, pf_sell = state["protocol_fee"] & 0xFFF, state["protocol_fee"] >> 12   # zeroForOne / oneForZero
    fee_buy = pf_buy + lp_fee - pf_buy * lp_fee / 1e6
    fee_sell = pf_sell + lp_fee - pf_sell * lp_fee / 1e6
    keep_buy, keep_sell = 1 - fee_buy / 1e6, 1 - fee_sell / 1e6
    rows, mismatch = [], 0.0
    for usd in SIZES:
        eth_in = int(usd / eth_usd * 1e18)
        eqty_in = int(usd / eqty_usd * 1e18)
        out_eqty = quote(True, eth_in)             # buy: ETH -> EQTY
        out_eth = quote(False, eqty_in)            # sell: EQTY -> ETH
        row = {"usd": usd,
               "buy_receive_eqty": round(out_eqty / 1e18, 2),
               "buy_cost_pct": round((usd / (out_eqty / 1e18) / eqty_usd - 1) * 100, 3),
               "sell_receive_usd": round(out_eth / 1e18 * eth_usd, 2),
               "sell_cost_pct": round((1 - out_eth / 1e18 * eth_usd / usd) * 100, 3),
               "buy_move_pct": None, "sell_move_pct": None}
        dx, dy = eth_in * keep_buy, eqty_in * keep_sell
        model_eqty, model_eth = y * dx / (x + dx), x * dy / (y + dy)
        mismatch = max(mismatch, abs(out_eqty / model_eqty - 1), abs(out_eth / model_eth - 1))
        row["buy_move_pct"] = round((((x + dx) / x) ** 2 - 1) * 100, 3)
        row["sell_move_pct"] = round(((y / (y + dy)) ** 2 - 1) * 100, 3)
        rows.append(row)
    moves_ok = sole and mismatch <= MOVE_TOLERANCE
    if sole and not moves_ok:
        WARNINGS.append(f"performance: quotes differ {mismatch:.2%} from the liquidity math – price moves not published")
    if not moves_ok:
        for r in rows:
            r["buy_move_pct"] = r["sell_move_pct"] = None
    if lp_fee != FEE_PIPS:
        WARNINGS.append(f"performance: LP fee of the main pool is {lp_fee / 1e4}% instead of 0.3%")
    return {
        "quoted_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "quoter": QUOTER,
        "lp_fee_pct": lp_fee / 1e4,
        "protocol_fee_pct": {"buy": pf_buy / 1e4, "sell": pf_sell / 1e4},
        "total_fee_pct": {"buy": round(fee_buy / 1e4, 4), "sell": round(fee_sell / 1e4, 4)},
        "dao_only_liquidity": sole,
        "quote_vs_math_max_diff_pct": round(mismatch * 100, 4),
        "moves_published": moves_ok,
        "buy_2pct_usd": round(x * (math.sqrt(1.02) - 1) / keep_buy / 1e18 * eth_usd, 2) if moves_ok else None,
        "sell_2pct_usd": round(y * (1 / math.sqrt(0.98) - 1) / keep_sell / 1e18 * eqty_usd, 2) if moves_ok else None,
        "pool_eth": round(x / 1e18, 4), "pool_eqty": round(y / 1e18, 2),
        "rows": rows,
    }


# ---------------------------------------------------------------- main
def update(now_iso: str) -> dict:
    now = datetime.fromisoformat(now_iso)
    today = now.date()
    closes = build_closes(sync_closes(today), today)
    if not closes:
        raise RuntimeError("no closing prices")
    last_day = max(closes)
    today_row = read_store().get(last_day, {})

    # current price: live pool price x latest ETH/USD swap (both at refresh time)
    eth_usd = closes[last_day]["eth_usd"]
    state, pos, imp = None, None, None
    try:
        state = pool_state()
        pos = lpmod.onchain_position(*FULL_RANGE)
    except Exception as exc:
        print(f"[performance] pool state unavailable: {exc}", file=sys.stderr)
        WARNINGS.append("performance: on-chain pool state unavailable – current price = last close, no quotes")
    if state:
        eqty_eth = 1 / (state["sqrt_x96"] / 2 ** 96) ** 2
        price_src = "live pool price (Uniswap StateView) × latest ETH/USD swap"
        try:
            imp = impact(state, pos, eth_usd)
        except Exception as exc:
            print(f"[performance] quotes failed: {exc}", file=sys.stderr)
            WARNINGS.append("performance: Uniswap quotes unavailable in this refresh")
    else:
        eqty_eth = closes[last_day]["eqty_eth"]
        price_src = "last on-chain close"
    eqty_usd = eqty_eth * eth_usd

    changes = []
    for n in PERIODS:
        ref_day = (today - timedelta(days=n)).isoformat()
        ref = closes.get(ref_day)
        changes.append({
            "days": n, "ref_date": ref_day,
            "ref_usd": ref and round(ref["eqty_usd"], 10),
            "usd_pct": ref and round((eqty_usd / ref["eqty_usd"] - 1) * 100, 3),
            "eth_pct": ref and round((eqty_eth / ref["eqty_eth"] - 1) * 100, 3),
        })

    out = {
        "updated_at": now_iso,
        "price": {"eqty_usd": round(eqty_usd, 10), "eqty_eth": eqty_eth, "eth_usd": round(eth_usd, 2),
                  "source": price_src, "eth_usd_time": today_row.get("eth_last") or None},
        "changes": changes,
        "closes": [{"date": d, "eqty_usd": round(c["eqty_usd"], 10), "eqty_eth": c["eqty_eth"],
                    "eth_usd": round(c["eth_usd"], 2)} for d, c in sorted(closes.items())[-31:]],
        "impact": imp,
    }
    (OUT / "performance.json").write_text(json.dumps(out, indent=1))
    print(f"[performance] price ${eqty_usd:.8f}; changes "
          + ", ".join(f"{c['days']}d {c['usd_pct']}%" for c in changes)
          + ("; quotes ok" if imp else "; no quotes"), flush=True)
    return out
