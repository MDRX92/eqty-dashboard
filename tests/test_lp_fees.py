"""Offline test of the LP fee totals in scripts/lp.py (fee_totals), with the real on-chain
counters of the DAO position read on 29-11-2026 (block 63,742,529).
Checks: before any collect the total equals the uncollected fees exactly; after a collect the
total stays the same and the collected part is reported; new fees add up; a liquidity change
pauses the figures. Run: python tests/test_lp_fees.py
"""
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import lp  # noqa: E402

base = json.loads((ROOT / "data" / "lp_fee_baseline.json").read_text())
L = int(base["liquidity"])
B = (int(base["fee_growth_inside0_last_x128"]), int(base["fee_growth_inside1_last_x128"]))
NOW = (76084745115604209077944379457069903, 62786746007565972043799974478154747891066)   # 29-11 07:54 UTC
Q = 1 << 128


def unc(last, now):
    return [L * ((n - l) % (1 << 256)) // Q / 1e18 for l, n in zip(last, now)]


def oc(liq, last, now):
    u = unc(last, now)
    return {"L": liq, "fgi_last": last, "fgi_now": now, "fee_eth": u[0], "fee_eqty": u[1], "owner": lp.POSITION}


def check(cond, msg):
    if not cond:
        raise SystemExit("FAIL: " + msg)
    print("ok  ", msg)


with tempfile.TemporaryDirectory() as tmp:
    lp.STATE = Path(tmp) / "lp_state.csv"
    lp.WARNINGS.clear()

    # 1. today: never collected -> total == uncollected (same figures as before this change)
    r = lp.fee_totals(oc(L, B, NOW), "2026-11-29")
    check(r["status"] == "ok" and r["total_eth"] == r["uncollected_eth"] and r["total_eqty"] == r["uncollected_eqty"],
          f"no collect: total = uncollected ({r['total_eth']:.6f} ETH, {r['total_eqty']:,.0f} EQTY)")
    check(abs(r["total_eth"] - 1.213922) < 1e-6 and abs(r["total_eqty"] - 1001794.28) < 0.01, "matches the on-chain check")
    check(r["collected_eth"] == 0 and not lp.WARNINGS, "nothing collected, no warning")

    # 2. the DAO collects on 30-11: the position's "last" counters jump to "now", uncollected -> 0
    r2 = lp.fee_totals(oc(L, NOW, NOW), "2026-11-30")
    check(r2["total_eth"] == r["total_eth"] and r2["total_eqty"] == r["total_eqty"], "after collect: total unchanged")
    check(r2["uncollected_eth"] == 0 and abs(r2["collected_eth"] - r["total_eth"]) < 1e-12, "collected part = earlier uncollected")
    check(any("fees collected between 2026-11-29 and 2026-11-30" in w for w in lp.WARNINGS), "warning on collect")

    # 3. more trading afterwards: total = collected + new uncollected
    later = (NOW[0] + Q // 10**3 * 10**3 // L * 10**18 // 10**3, NOW[1])   # a little more ETH fee growth
    r3 = lp.fee_totals(oc(L, NOW, later), "2026-12-01")
    check(abs(r3["total_eth"] - (r3["collected_eth"] + r3["uncollected_eth"])) < 1e-12 and r3["total_eth"] > r2["total_eth"],
          "later: total = collected + new uncollected, and grows")

    # 4. liquidity changed -> paused
    lp.WARNINGS.clear()
    r4 = lp.fee_totals(oc(L + 10**18, NOW, later), "2026-12-02")
    check(r4["status"] == "paused" and any("paused" in w for w in lp.WARNINGS), "liquidity change pauses the fee figures")
    check(len(lp.STATE.read_text().splitlines()) == 5, "one state row per day stored")
print("all lp fee tests passed")
