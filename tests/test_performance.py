"""Offline test of scripts/performance.py (no CDP, no network).

Simulates the CDP closes query and a Base node (StateView + V4Quoter) for a full-range pool,
then checks: close-to-close changes, carry-over on days without swaps, exact quotes, price
moves, the "DAO is not the only LP" guard and the fallback when the node is unreachable.
Run: python tests/test_performance.py
"""
import json
import math
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import performance as pf  # noqa: E402

TODAY = date(2026, 11, 29)
Q96 = 2 ** 96
PROTOCOL_FEE = 500 | (500 << 12)        # 0.05% each direction, as on the live pool
KEEP = 1 - (500 + 3000 - 500 * 3000 / 1e6) / 1e6


def sqrt_eqty(eth_per_eqty):           # main pool: price = EQTY per ETH
    return math.sqrt(1 / eth_per_eqty) * Q96


def sqrt_eth(usd):                     # WETH/USDC: price = USDC(6) per WETH(18)
    return math.sqrt(usd / 1e12) * Q96


def closes_rows():
    rows = []
    for i in range(45, -1, -1):
        d = TODAY - timedelta(days=i)
        rows.append({"k": "eth", "date": d.isoformat(), "sqrt_price": sqrt_eth(2000 - i), "last_swap": f"{d} 23:59:59"})
        if d.isoformat() not in ("2026-11-22", "2026-11-23"):      # two days without EQTY swaps
            rows.append({"k": "eqty", "date": d.isoformat(), "sqrt_price": sqrt_eqty(1e-6 * (1 + i / 100)),
                         "last_swap": f"{d} 20:00:00"})
    return rows


class FakeNode:
    """Full-range constant-product pool, EQTY price 1e-6 ETH, like StateView + V4Quoter."""
    def __init__(self, L_pool, L_dao, eth_per_eqty=1e-6, broken=False):
        self.L, self.Ld, self.sp, self.broken = L_pool, L_dao, math.sqrt(1 / eth_per_eqty), broken

    def call(self, to, data):
        if self.broken:
            raise RuntimeError("node down")
        if data.startswith("0xc815641c"):
            return "0x" + "".join(pf.w(v) for v in (int(self.sp * Q96), 1000, PROTOCOL_FEE, 3000))
        if data.startswith("0xfa6793d5"):
            return "0x" + pf.w(self.L)
        if data.startswith("0xaa9d21cb"):
            ws = [int(data[10 + i:74 + i], 16) for i in range(0, len(data) - 10, 64)]
            zero_for_one, amount = ws[6], ws[7]
            x, y = self.L / self.sp, self.L * self.sp
            dx = amount * KEEP
            out = y * dx / (x + dx) if zero_for_one else x * dx / (y + dx)
            return "0x" + pf.w(int(out)) + pf.w(100000)
        raise AssertionError("unexpected call " + data[:10])


extra_rows = []


def run(node, store):
    pf.WARNINGS.clear()
    pf.STORE = store
    pf.run_query = lambda sql: closes_rows() + extra_rows
    pf.eth_call = node.call
    pf.lpmod.onchain_position = lambda tl, tu: {"L": node.Ld}
    with tempfile.TemporaryDirectory() as out:
        pf.OUT = Path(out)
        pf.update(f"{TODAY}T06:30:00+00:00")
        return json.loads((Path(out) / "performance.json").read_text())


def check(cond, msg):
    if not cond:
        raise SystemExit("FAIL: " + msg)
    print("ok  ", msg)


# 1. calldata matches the standard ABI encoding
try:
    from eth_abi import encode
    ref = "0xaa9d21cb" + encode(["((address,address,uint24,int24,address),bool,uint128,bytes)"],
                                [((pf.ZERO, pf.EQTY, 3000, 60, pf.ZERO), True, 123456789, b"")]).hex()
    check(pf.quote_calldata(True, 123456789) == ref, "quote calldata = ABI encoding")
except ImportError:
    print("skip calldata check (eth_abi not installed)")

with tempfile.TemporaryDirectory() as tmp:
    store = Path(tmp) / "daily_close.csv"
    L = int(5e21)
    out = run(FakeNode(L, L), store)
    p, ch = out["price"], {c["days"]: c for c in out["changes"]}
    check(abs(p["eqty_eth"] - 1e-6) / 1e-6 < 1e-9, "current price = live pool price")
    check(abs(p["eth_usd"] - 2000) < 0.01, "ETH/USD = today's last swap")
    # close of 22 and 23 Nov carried over from 21 Nov (i = 8): 1e-6 * 1.08 ETH
    closes = {c["date"]: c for c in out["closes"]}
    check(closes["2026-11-22"]["eqty_eth"] == closes["2026-11-21"]["eqty_eth"], "day without swaps keeps previous close")
    exp7 = (1e-6 * 2000) / (closes["2026-11-22"]["eqty_eth"] * (2000 - 7)) - 1
    check(abs(ch[7]["usd_pct"] / 100 - exp7) < 1e-5 and ch[7]["ref_date"] == "2026-11-22", "7-day change vs close of D-7")
    check(abs(ch[30]["eth_pct"] / 100 - (1 / 1.30 - 1)) < 1e-5, "30-day change in ETH")
    imp = out["impact"]
    check(imp and imp["moves_published"] and imp["dao_only_liquidity"], "quotes + moves published when DAO is the only LP")
    r = imp["rows"][2]
    x = L / math.sqrt(1e6) / 1e18 * 2000                      # ETH side in USD
    check(abs(r["buy_move_pct"] / 100 - ((x + 1000 * KEEP) / x) ** 2 + 1) < 1e-4, "buy $1k price move = liquidity math incl. protocol fee")
    check(imp["total_fee_pct"]["buy"] == 0.3498 and imp["protocol_fee_pct"]["sell"] == 0.05, "fees per direction reported")
    check(0.3 < r["buy_cost_pct"] < r["buy_move_pct"], "buy cost includes fee and is below the move")
    check(imp["quote_vs_math_max_diff_pct"] < 0.01, "quotes agree with the math")
    check(imp["buy_2pct_usd"] and abs(imp["buy_2pct_usd"] - x * (math.sqrt(1.02) - 1) / KEEP) < 0.05, "+2% size")

    check(not any("uncertain" in w for w in pf.WARNINGS), "no ordering warning for single-swap blocks")

    # three swaps in one block, listed out of order (log_index restarts per transaction):
    # sell 30k EQTY, then buy with 0.01 ETH, then sell 10k EQTY -> close = price after the last sell
    Lf, sp = 5e21, math.sqrt(1e6)                      # EQTY per ETH = 1e6
    def sell(sp, eqty):                                 # EQTY in, ETH out (fee on input)
        dy = eqty * 1e18 * KEEP; y = Lf * sp; sp2 = (y + dy) / Lf
        return sp2, (Lf / sp - Lf / sp2), -eqty * 1e18
    def buy(sp, eth):                                   # ETH in, EQTY out
        dx = eth * 1e18 * KEEP; x = Lf / sp; sp2 = Lf / (x + dx)
        return sp2, -eth * 1e18, (Lf * sp - Lf * sp2)
    seq, cur = [], sp
    for f, a in ((sell, 30000), (buy, 0.01), (sell, 10000)):
        cur, a0, a1 = f(cur, a)
        seq.append({"k": "eqty", "date": str(TODAY), "tx": f"0x{len(seq)}", "li": 5 - len(seq) * 2,
                    "last_swap": f"{TODAY} 05:00:00", "sqrt_price": cur * Q96, "amount0": a0, "amount1": a1,
                    "liquidity": Lf})
    final = seq[-1]["sqrt_price"]
    shuffled = [seq[1], seq[2], seq[0]]
    check(pf.last_swap(shuffled, "t")["sqrt_price"] == final and not pf.WARNINGS[-1:] == ["x"],
          "last of 3 swaps in one block found from the price chain, not from log_index")
    pf.WARNINGS.clear()
    odd = [dict(seq[0]), dict(seq[2])]                  # two swaps that don't chain: ambiguous
    pf.last_swap(odd, "t")
    check(any("uncertain" in w for w in pf.WARNINGS), "warning when swaps in the last block cannot be ordered")

    out = run(FakeNode(L * 2, L), store)
    check(out["impact"]["rows"][0]["buy_move_pct"] is None and out["impact"]["buy_2pct_usd"] is None
          and any("not the only liquidity" in w for w in pf.WARNINGS), "other LP present -> only quotes, warning")

    out = run(FakeNode(L, L, broken=True), store)
    check(out["impact"] is None and out["price"]["source"] == "last on-chain close"
          and out["changes"][0]["usd_pct"] is not None, "node down -> closes only, no quotes")
    check(store.exists() and len(store.read_text().splitlines()) == 47, "closes stored incrementally (46 days)")
print("all performance tests passed")
