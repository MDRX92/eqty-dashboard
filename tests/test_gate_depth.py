"""Offline test of scripts/gate_depth.py against a real Gate.io order book (snapshot 29-11-2026 07:42 UTC).
Run: python tests/test_gate_depth.py
"""
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import gate_depth as g  # noqa: E402

BOOK = json.loads((ROOT / "tests" / "fixtures" / "gate_book_2026-11-29.json").read_text())


def check(cond, msg):
    if not cond:
        raise SystemExit("FAIL: " + msg)
    print("ok  ", msg)


s = g.summarise(BOOK)
check(s["best_bid"] == 0.0011527 and s["best_ask"] == 0.0011561, "best bid / ask")
check(abs(s["spread_pct"] - 0.295) < 0.001, "spread 0.295%")
# hand check: bids >= mid*0.98 = 0.0011313 -> 7 levels; asks <= mid*1.02 -> 2 levels
mid = (0.0011527 + 0.0011561) / 2
bid2 = sum(float(p) * float(q) for p, q in BOOK["bids"] if float(p) >= mid * 0.98)
ask2 = sum(float(p) * float(q) for p, q in BOOK["asks"] if float(p) <= mid * 1.02)
check(abs(s["bid_2"] - bid2) < 0.01 and abs(s["ask_2"] - ask2) < 0.01, f"±2% depth = hand sum (bid {bid2:.2f}, ask {ask2:.2f})")
check(s["ask_10_full"] == 1 and s["bid_10_full"] == 1, "fetched levels cover ±10%")

t = {r["usd"]: r for r in g.walk(BOOK, s["mid"])}
check(t[100]["buy_complete"] and t[100]["sell_complete"], "$100 fills both ways")
# buying $100 by hand: five full ask levels, the rest at 0.0011918
lv = [(0.0011561, 3200), (0.0011656, 86), (0.0011915, 9319), (0.0011916, 16154), (0.0011917, 30000)]
exp = sum(q for _, q in lv) + (100 - sum(p * q for p, q in lv)) / 0.0011918
check(abs(t[100]["buy_receive_eqty"] - exp) < 0.05, "$100 buy walks the asks exactly")
check(not t[1000]["sell_complete"] and t[1000]["sell_filled_usd"] < 1000, "$1k sell not fillable within -50% (flagged)")
check(t[5000]["sell_filled_usd"] == t[1000]["sell_filled_usd"], "sell stops at the -50% limit, ignores near-zero bids")
check(all(t[a]["buy_cost_pct"] <= t[b]["buy_cost_pct"] for a, b in ((100, 500), (500, 1000), (1000, 5000))),
      "buy cost rises with size")

with tempfile.TemporaryDirectory() as tmp:
    g.STORE, g.OUT = Path(tmp) / "gate_depth.csv", Path(tmp) / "gate_depth.json"
    g.fetch = lambda: BOOK
    g.main()
    g.main()                                        # same book id: stored once
    check(len(g.read_store()) == 1, "snapshot stored once per book id")
    other = dict(BOOK, id=BOOK["id"] + 1, current=BOOK["current"] + 6 * 3600 * 1000)
    g.fetch = lambda: other
    g.main()
    out = json.loads(g.OUT.read_text())
    check(out["median_7d"]["snapshots"] == 2 and out["median_7d"]["bid_2"] == s["bid_2"], "7-day median over snapshots")
    check(len(out["trades"]) == 4 and out["latest"]["book_id"] == other["id"], "json has latest snapshot and trades")

    # Gate down or odd book: previous snapshot kept, a warning instead of a failed daily run
    before_json, before_csv = g.OUT.read_text(), g.STORE.read_text()
    def down():
        raise RuntimeError("Gate order book unavailable: timeout")
    g.fetch = down
    g.WARNINGS.clear()
    check(g.update() is None and g.OUT.read_text() == before_json and g.STORE.read_text() == before_csv,
          "Gate down -> previous snapshot kept")
    check(any("no order book snapshot" in w for w in g.WARNINGS), "Gate down -> warning for meta.json")
    odd = dict(BOOK, id=BOOK["id"] + 2, bids=[["1.5", "10"]], asks=[["1.6", "10"]])   # mid >= 1: implausible
    g.fetch = lambda: odd
    g.WARNINGS.clear()
    check(g.update() is None and g.OUT.read_text() == before_json and g.STORE.read_text() == before_csv,
          "implausible book -> previous snapshot kept, nothing stored")
    check(any("snapshot not used" in w for w in g.WARNINGS), "implausible book -> warning for meta.json")
print("all gate depth tests passed")
