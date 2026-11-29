"""Gate.io EQTY/USDT order book depth – measured snapshots, no estimates. Uses no CDP queries.

Runs once a day inside the daily data run (scripts/update.py, workflow update.yml) and takes one
snapshot of Gate's public order book
(top 100 levels per side) and stores a summary row in data/gate_depth.csv:
  - best bid / best ask / mid price and spread
  - USDT available within ±1%, ±2%, ±5% and ±10% of the mid price, per side
  - whether the fetched levels reach that far (otherwise the value is a lower bound)
It then writes site/data/gate_depth.json with the latest snapshot, what one buy or sell of
$100 / $500 / $1,000 / $5,000 would do against that book (walking the levels, excluding Gate's
trading fee), and the median of the snapshots of the last 7 days.

A single snapshot is a fact at that moment only: market-making bots (including the EQTY DAO's
own bot) move their orders all the time. That is why the 7-day median is shown next to it.
Run: python scripts/gate_depth.py
"""
import csv
import json
import statistics
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
STORE = ROOT / "data" / "gate_depth.csv"
OUT = ROOT / "site" / "data" / "gate_depth.json"
URL = "https://api.gateio.ws/api/v4/spot/order_book"
PAIR = "EQTY_USDT"
LIMIT = 100
BANDS = [1, 2, 5, 10]
SIZES = [100, 500, 1000, 5000]
MAX_WALK = 0.5          # a trade is only walked through levels within ±50% of the mid price
HISTORY_DAYS = 7
WARNINGS: list[str] = []
FIELDS = (["time", "book_id", "best_bid", "best_ask", "mid", "spread_pct", "bid_levels", "ask_levels"]
          + [f"{side}_{b}" for b in BANDS for side in ("bid", "ask")]
          + [f"{side}_{b}_full" for b in BANDS for side in ("bid", "ask")])


def fetch() -> dict:
    last = None
    for _ in range(3):
        try:
            r = requests.get(URL, params={"currency_pair": PAIR, "limit": LIMIT, "with_id": "true"},
                             headers={"Accept": "application/json"}, timeout=20)
            r.raise_for_status()
            d = r.json()
            if d.get("asks") and d.get("bids"):
                return d
            last = "empty book"
        except Exception as exc:
            last = exc
    raise RuntimeError(f"Gate order book unavailable: {last}")


def levels(raw) -> list[tuple[float, float]]:
    return [(float(p), float(q)) for p, q in raw if float(p) > 0 and float(q) > 0]


def summarise(book: dict) -> dict:
    asks, bids = levels(book["asks"]), levels(book["bids"])
    bb, ba = bids[0][0], asks[0][0]
    if ba <= bb:
        raise RuntimeError(f"crossed book: bid {bb} >= ask {ba}")
    mid = (bb + ba) / 2
    t = datetime.fromtimestamp(int(book.get("current") or 0) / 1000, timezone.utc) if book.get("current") \
        else datetime.now(timezone.utc)
    row = {"time": t.isoformat(timespec="seconds"), "book_id": book.get("id", ""),
           "best_bid": bb, "best_ask": ba, "mid": mid, "spread_pct": round((ba / bb - 1) * 100, 4),
           "bid_levels": len(bids), "ask_levels": len(asks)}
    for b in BANDS:
        lo, hi = mid * (1 - b / 100), mid * (1 + b / 100)
        row[f"bid_{b}"] = round(sum(p * q for p, q in bids if p >= lo), 2)
        row[f"ask_{b}"] = round(sum(p * q for p, q in asks if p <= hi), 2)
        # the fetched levels reach the band edge -> complete; otherwise the value is a lower bound
        row[f"bid_{b}_full"] = int(bids[-1][0] < lo or len(bids) < LIMIT)
        row[f"ask_{b}_full"] = int(asks[-1][0] > hi or len(asks) < LIMIT)
    return row


def walk(book: dict, mid: float) -> list[dict]:
    """One market buy / sell of each size against the snapshot (Gate's trading fee not included)."""
    asks, bids = levels(book["asks"]), levels(book["bids"])
    out = []
    for usd in SIZES:
        r = {"usd": usd}
        # buy: spend `usd` USDT on asks
        left, got, last = usd, 0.0, None
        for p, q in asks:
            if p > mid * (1 + MAX_WALK):
                break
            take = min(left, p * q)
            got += take / p
            left -= take
            last = p
            if left <= 1e-9:
                break
        r["buy_filled_usd"] = round(usd - left, 2)
        r["buy_receive_eqty"] = round(got, 2)
        r["buy_cost_pct"] = round(((usd - left) / got / mid - 1) * 100, 3) if got else None
        r["buy_move_pct"] = round((last / mid - 1) * 100, 3) if last else None
        # sell: EQTY worth `usd` at the mid price into bids
        qty, recv, last = usd / mid, 0.0, None
        for p, q in bids:
            if p < mid * (1 - MAX_WALK):
                break
            take = min(qty, q)
            recv += take * p
            qty -= take
            last = p
            if qty <= 1e-9:
                break
        sold = usd / mid - qty
        r["sell_filled_usd"] = round(sold * mid, 2)
        r["sell_receive_usd"] = round(recv, 2)
        r["sell_cost_pct"] = round((1 - recv / (sold * mid)) * 100, 3) if sold > 0 else None
        r["sell_move_pct"] = round((last / mid - 1) * 100, 3) if last else None
        r["buy_complete"] = left <= 1e-6
        r["sell_complete"] = qty <= 1e-9
        out.append(r)
    return out


def read_store() -> list[dict]:
    if not STORE.exists():
        return []
    with open(STORE, newline="") as f:
        return list(csv.DictReader(f))


def history(rows: list[dict], now: datetime) -> dict:
    since = (now - timedelta(days=HISTORY_DAYS)).isoformat()
    recent = [r for r in rows if r["time"] >= since]
    med = lambda k: round(statistics.median(float(r[k]) for r in recent), 2) if recent else None
    out = {"days": HISTORY_DAYS, "snapshots": len(recent),
           "first": recent[0]["time"] if recent else None, "spread_pct": med("spread_pct")}
    for b in BANDS:
        out[f"bid_{b}"], out[f"ask_{b}"] = med(f"bid_{b}"), med(f"ask_{b}")
    return out


def problems(out: dict) -> list[str]:
    """Same plausibility rules as tests/check_site.py, so a bad snapshot never blocks the daily publish."""
    lt, bad = out.get("latest") or {}, []
    num = lambda v: isinstance(v, (int, float)) and v == v and abs(v) != float("inf")
    if not (num(lt.get("mid")) and 1e-7 < lt["mid"] < 1):
        bad.append(f"mid implausible ({lt.get('mid')})")
    if not (num(lt.get("spread_pct")) and 0 <= lt["spread_pct"] < 100):
        bad.append(f"spread implausible ({lt.get('spread_pct')})")
    for key in ("bid_2", "ask_2", "bid_10", "ask_10"):
        if not (num(lt.get(key)) and lt[key] >= 0):
            bad.append(f"{key} not numeric")
    if len(out.get("trades") or []) != len(SIZES):
        bad.append("trade sizes missing")
    return bad


def update() -> dict | None:
    """Take today's snapshot. Returns the new gate_depth.json content, or None (previous file kept)."""
    try:
        book = fetch()
        snap = summarise(book)
        out_rows = walk(book, snap["mid"])
    except Exception as exc:
        WARNINGS.append(f"gate_depth: no order book snapshot today ({exc}); previous snapshot kept")
        return None
    rows = [r for r in read_store() if r.get("book_id") != str(snap["book_id"])] + \
           [{k: snap[k] for k in FIELDS}]
    rows.sort(key=lambda r: r["time"])
    now = datetime.fromisoformat(snap["time"])
    out = {"updated_at": snap["time"], "pair": PAIR, "levels_fetched": LIMIT,
           "latest": snap, "trades": out_rows, "median_7d": history(rows, now)}
    bad = problems(out)
    if bad:
        WARNINGS.append("gate_depth: snapshot not used (" + "; ".join(bad) + "); previous snapshot kept")
        return None
    STORE.parent.mkdir(parents=True, exist_ok=True)
    with open(STORE, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, indent=1))
    print(f"[gate_depth] {snap['time']}: mid {snap['mid']:.7f}, spread {snap['spread_pct']}%, "
          f"±2% bid ${snap['bid_2']} / ask ${snap['ask_2']}; {len(rows)} snapshots stored", flush=True)
    return out


def main() -> int:
    out = update()
    for w_ in WARNINGS:
        print("[WARN]", w_, file=sys.stderr)
    return 0 if out else 1


if __name__ == "__main__":
    sys.exit(main())
