"""DAO liquidity position in the main ETH/EQTY Uniswap v4 pool (daily refreshable).

The DAO seeded the pool at launch (2025-10-10) with a single full-range position
(wallet 0xa0f71c..., confirmed DAO) and never withdrew. This computes, per day:
  - the position's token split (ETH / EQTY) and USD value (liquidity math)
  - the "just HODL" value of the originally deposited tokens
  - impermanent loss = position value - HODL value
  - fees: token amounts (ETH from buys, EQTY from sells) x 0.3% x the position's share,
    valued at each day's prices; the current totals are read on-chain (uncollected fees)

Current state is read on-chain from Uniswap v4 (StateView, position NFT #367456) via a
public Base RPC: exact position amounts, pool price and uncollected fees. All "now"
figures (position, fees, HODL) use one price basis: pool price x latest ETH/USD.

ModifyLiquidity events are stored incrementally in data/lp_modliq.csv so only the
last two months are re-queried each day. token0 = ETH (native), token1 = EQTY,
both 18 decimals, so pool price P = token1/token0 = EQTY-per-ETH = eth_usd / eqty_usd.
"""
import csv
import json
import math
import sys
from collections import defaultdict
from datetime import date, datetime, timezone, timedelta
from pathlib import Path

import requests

import market
from cdp_client import run_query

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
OUT = ROOT / "site" / "data"
STORE = DATA / "lp_modliq.csv"

POOL = "b2f142b923e23ade711c816a543bf1443f3f911fd2effbe9a417ae94bb8f8f25"
PM = "0x498581ff718922c3f8e6a244956af099b2652b2b"
POSITION = "0xa0f71c74054bcd9b1009b63770b7c6bdb227297c"  # confirmed DAO liquidity wallet
EQTY = "0xc71f37d9bf4c5d1e7fe4bccb97e6f30b11b37d29"
OWNER = "EQTY DAO"
FEE = 0.003
START = date(2025, 10, 1)
# Uniswap v4 on Base: the DAO's position is NFT #367456 in the PositionManager (minted 2025-10-10)
POSM = "0x7c5f5a4bbd8fd63184577525326123b519429bdc"
STATE_VIEW = "0xa3c0c9b65bad0b08107aa264b0f3db444b867a71"
TOKEN_ID = 367456
RPCS = ["https://mainnet.base.org", "https://base-rpc.publicnode.com"]
FIELDS = ["ts", "lp", "liq", "tick_lower", "tick_upper", "tx", "li"]
# Fee counters right after the deposit (see the file). Total fees earned since the deposit =
# L x (feeGrowthInside now - baseline) / 2^128: stays correct after fees are collected.
BASELINE = DATA / "lp_fee_baseline.json"
STATE = DATA / "lp_state.csv"
STATE_FIELDS = ["date", "liquidity", "fgi0_last", "fgi1_last", "fgi0_now", "fgi1_now", "owner"]
WARNINGS: list[str] = []

MODLIQ = """
SELECT block_timestamp AS ts, transaction_from AS lp,
       toFloat64(variantElement(parameters['liquidityDelta'],'Int256')) AS liq,
       toFloat64(variantElement(parameters['tickLower'],'Int256')) AS tick_lower,
       toFloat64(variantElement(parameters['tickUpper'],'Int256')) AS tick_upper,
       transaction_hash AS tx, log_index AS li
FROM base.events
WHERE address = '{pm}' AND event_name = 'ModifyLiquidity'
  AND parameters['id'] = unhex('{pool}')
  AND block_timestamp >= '{start}' AND block_timestamp < '{end}'
"""


def months(start, end):
    cur = date(start.year, start.month, 1)
    while cur <= end:
        nxt = date(cur.year + (cur.month == 12), cur.month % 12 + 1, 1)
        yield cur, nxt
        cur = nxt


def read_store():
    if not STORE.exists():
        return []
    with open(STORE, newline="") as f:
        return list(csv.DictReader(f))


def sync_modliq(today):
    rows = read_store()
    if rows:
        last = max(r["ts"] for r in rows)[:10]
        ranges = [(date.fromisoformat(last).replace(day=1), today + timedelta(days=1))]
    else:
        ranges = list(months(START, today))
        print(f"[lp] backfilling ModifyLiquidity in {len(ranges)} chunks", flush=True)
    seen = {(r["tx"], str(r["li"])) for r in rows}
    added = 0
    for s, e in ranges:
        sql = MODLIQ.format(pm=PM, pool=POOL, start=f"{s} 00:00:00", end=f"{e} 00:00:00")
        for r in run_query(sql):
            key = (str(r["tx"]), str(r["li"]))
            if key not in seen:
                seen.add(key)
                rows.append({"ts": str(r["ts"]), "lp": str(r["lp"]).lower(), "liq": r["liq"],
                             "tick_lower": r["tick_lower"], "tick_upper": r["tick_upper"],
                             "tx": str(r["tx"]), "li": r["li"]})
                added += 1
    rows.sort(key=lambda r: (r["ts"], int(float(r["li"]))))
    STORE.parent.mkdir(parents=True, exist_ok=True)
    with open(STORE, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    print(f"[lp] modliq events: +{added}, total {len(rows)}", flush=True)
    return rows


def amounts(L, P, Pa, Pb):
    """token0 (ETH) and token1 (EQTY), raw units, for liquidity L at price P (token1/token0)."""
    sp, spa, spb = math.sqrt(P), math.sqrt(Pa), math.sqrt(Pb)
    if sp <= spa:
        return L * (1 / spa - 1 / spb), 0.0
    if sp < spb:
        return L * (1 / sp - 1 / spb), L * (sp - spa)
    return 0.0, L * (spb - spa)


DEPOSIT_SQL = f"""
SELECT round(sum(toFloat64(variantElement(parameters['value'],'UInt256'))/1e18), 2) AS eqty
FROM base.events
WHERE address = '{EQTY}' AND event_name = 'Transfer'
  AND variantElement(parameters['from'],'String') = '{POSITION}'
  AND variantElement(parameters['to'],'String') = '{PM}'
"""


def deposit_eqty_direct():
    """EQTY the DAO actually sent into the pool at launch (direct on-chain transfers)."""
    try:
        rows = run_query(DEPOSIT_SQL)
        v = rows[0].get("eqty") if rows else None
        return float(v) if v else None
    except Exception as exc:
        print(f"[lp] deposit query failed: {exc}", file=sys.stderr)
        return None


def live_reserves():
    """Current pool reserves from DexScreener: (ETH, EQTY, USD). None if unavailable.

    baseToken = EQTY, quoteToken = ETH, so liquidity.quote = ETH and liquidity.base = EQTY.
    Tries the pair endpoint, then the token endpoint, with a retry; never raises.
    """
    import time as _t
    want = "0x" + POOL
    urls = ["https://api.dexscreener.com/latest/dex/pairs/base/" + POOL,
            "https://api.dexscreener.com/latest/dex/tokens/" + EQTY]
    hdr = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}
    for url in urls:
        for attempt in (1, 2):
            try:
                r = requests.get(url, headers=hdr, timeout=20).json()
                pairs = r.get("pairs") or ([r["pair"]] if r.get("pair") else [])
                for pr in (pairs or []):
                    if str(pr.get("pairAddress", "")).lower() != want:
                        continue
                    liq = pr.get("liquidity") or {}
                    if liq.get("base") and liq.get("quote"):
                        return float(liq["quote"]), float(liq["base"]), float(liq["usd"])
            except Exception:
                pass
            _t.sleep(2)
    print("[lp] live reserves unavailable (all sources); using model", file=sys.stderr)
    return None


def _i24(n):
    return format((1 << 256) + n if n < 0 else n, "064x")


def onchain_position(tick_lower, tick_upper):
    """Read the DAO position from Uniswap v4 StateView. Returns dict or None; never raises.

    liquidity, pool price P (EQTY per ETH), principal amounts (ETH, EQTY) and the
    uncollected fees (ETH, EQTY) = L x (feeGrowthInside now - at last modification) / 2^128.
    """
    pool, salt = POOL, format(TOKEN_ID, "064x")
    tl, tu = _i24(int(tick_lower)), _i24(int(tick_upper))
    calls = {
        "slot0": "0xc815641c" + pool,
        "pos": "0xdacf1d2f" + pool + POSM[2:].rjust(64, "0") + tl + tu + salt,
        "fgi": "0x53e9c1fb" + pool + tl + tu,
        "owner": None,
    }
    calls["owner"] = "0x6352211e" + salt
    for url in RPCS:
        try:
            out = {}
            for k, data in calls.items():
                to = POSM if k == "owner" else STATE_VIEW
                r = requests.post(url, json={"jsonrpc": "2.0", "id": 1, "method": "eth_call",
                                             "params": [{"to": to, "data": data}, "latest"]}, timeout=20).json()
                res = r.get("result")
                if not res or res == "0x":
                    raise ValueError(f"{k}: {r.get('error')}")
                out[k] = [int(res[2 + i:66 + i], 16) for i in range(0, len(res) - 2, 64)]
            sqrt_p = out["slot0"][0] / 2 ** 96
            L, f0_last, f1_last = out["pos"][:3]
            f0_now, f1_now = out["fgi"][:2]
            mod = 1 << 256
            fee0 = L * ((f0_now - f0_last) % mod) // (1 << 128)
            fee1 = L * ((f1_now - f1_last) % mod) // (1 << 128)
            P = sqrt_p ** 2
            a0, a1 = amounts(float(L), P, 1.0001 ** tick_lower, 1.0001 ** tick_upper)
            owner = "0x" + format(out["owner"][0], "040x")
            return {"L": L, "P": P, "eth": a0 / 1e18, "eqty": a1 / 1e18,
                    "fee_eth": fee0 / 1e18, "fee_eqty": fee1 / 1e18, "owner": owner, "rpc": url,
                    "fgi_last": (f0_last, f1_last), "fgi_now": (f0_now, f1_now)}
        except Exception as exc:
            print(f"[lp] on-chain read via {url} failed: {exc}", file=sys.stderr)
    return None


def fee_totals(oc, today_iso):
    """Fees earned since the deposit (collected + uncollected), exact from Uniswap's fee counters.

    Returns {"status": "ok", total/collected/uncollected in tokens} or {"status": "paused", reason}
    when the position's liquidity changed (then the deposit-vs-HODL comparison needs a new basis).
    Also stores one state row per day in data/lp_state.csv and warns when fees were collected.
    """
    base = json.loads(BASELINE.read_text())
    L, (l0, l1), (n0, n1) = int(oc["L"]), oc["fgi_last"], oc["fgi_now"]
    rows = []
    if STATE.exists():
        with open(STATE, newline="") as f:
            rows = [r for r in csv.DictReader(f) if r["date"] != today_iso]
    prev = rows[-1] if rows else None
    rows.append({"date": today_iso, "liquidity": L, "fgi0_last": l0, "fgi1_last": l1,
                 "fgi0_now": n0, "fgi1_now": n1, "owner": oc["owner"]})
    with open(STATE, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=STATE_FIELDS)
        w.writeheader()
        w.writerows(rows)

    if L != int(base["liquidity"]):
        WARNINGS.append(f"lp: liquidity of position #{TOKEN_ID} changed ({base['liquidity']} -> {L}); "
                        f"fee totals and the HODL comparison are paused until the deposit basis is updated")
        return {"status": "paused", "reason": "liquidity changed"}
    mod, q128 = 1 << 256, 1 << 128
    b0, b1 = int(base["fee_growth_inside0_last_x128"]), int(base["fee_growth_inside1_last_x128"])
    tot0 = L * ((n0 - b0) % mod) // q128
    tot1 = L * ((n1 - b1) % mod) // q128
    unc0 = L * ((n0 - l0) % mod) // q128
    unc1 = L * ((n1 - l1) % mod) // q128
    col0, col1 = tot0 - unc0, tot1 - unc1
    if prev and (int(prev["fgi0_last"]), int(prev["fgi1_last"])) != (l0, l1):
        d0 = L * ((l0 - int(prev["fgi0_last"])) % mod) // q128
        d1 = L * ((l1 - int(prev["fgi1_last"])) % mod) // q128
        WARNINGS.append(f"lp: fees collected between {prev['date']} and {today_iso}: "
                        f"{d0 / 1e18:.4f} ETH + {d1 / 1e18:,.0f} EQTY")
    return {"status": "ok", "total_eth": tot0 / 1e18, "total_eqty": tot1 / 1e18,
            "collected_eth": col0 / 1e18, "collected_eqty": col1 / 1e18,
            "uncollected_eth": unc0 / 1e18, "uncollected_eqty": unc1 / 1e18}


def compute(events):
    pos_L, tlo, thi, first_add = 0.0, None, None, None
    for r in events:
        if r["lp"] == POSITION:
            liq = float(r["liq"])
            pos_L += liq
            if liq > 0:
                first_add = r["ts"][:10] if first_add is None else min(first_add, r["ts"][:10])
                tl, tu = float(r["tick_lower"]), float(r["tick_upper"])
                tlo = tl if tlo is None else min(tlo, tl)
                thi = tu if thi is None else max(thi, tu)
    Pa, Pb = 1.0001 ** tlo, 1.0001 ** thi

    by_day = defaultdict(float)
    for r in events:
        by_day[r["ts"][:10]] += float(r["liq"])
    days_sorted = sorted(by_day)
    total_L, cum = {}, 0.0
    for d in days_sorted:
        cum += by_day[d]
        total_L[d] = cum

    def share_on(d):
        earlier = [x for x in days_sorted if x <= d]
        tot = total_L[earlier[-1]] if earlier else pos_L
        return min(1.0, pos_L / tot) if tot > 0 else 1.0

    swaps = market.load_swaps()
    eth = {r["date"]: float(r["eth_usd"]) for r in market.read_csv(DATA / "eth_usd.csv")}
    trades, vwap = market.enrich(swaps, eth, market.load_pools())
    vol_day = defaultdict(float)
    fee_eth_day, fee_eqty_day = defaultdict(float), defaultdict(float)
    for t in trades:
        if t["main"]:          # fees accrue only in the DAO's own pool (ETH/EQTY 0.3%)
            vol_day[t["day"]] += t["usd"]
            # the fee is taken from the input token: ETH for buys, EQTY for sells
            if t["side"] == "buy":
                if eth.get(t["day"]):
                    fee_eth_day[t["day"]] += t["usd"] / eth[t["day"]] * FEE
            else:
                fee_eqty_day[t["day"]] += t["eqty"] * FEE

    vwap_keys, eth_keys = sorted(vwap), sorted(eth)

    def ff(mapping, keys, d):
        if d in mapping:
            return mapping[d]
        earlier = [k for k in keys if k <= d]
        return mapping[earlier[-1]] if earlier else (mapping[keys[0]] if keys else None)

    # start at the DAO's first deposit, never earlier (no fees before the position existed)
    launch = first_add or (min(vwap) if vwap else str(date.today()))
    if vwap and launch < min(vwap):
        launch = min(vwap)
    e0, h0 = ff(vwap, vwap_keys, launch), ff(eth, eth_keys, launch)
    P0 = h0 / e0
    dep_eth, dep_eqty_math = amounts(pos_L, P0, Pa, Pb)
    dep_eth /= 1e18
    dep_eqty_math /= 1e18
    dep_eqty = deposit_eqty_direct() or round(dep_eqty_math, 2)   # prefer the on-chain transfer total
    deposit_usd = dep_eth * h0 + dep_eqty * e0

    series, fees_hist, cum_eth, cum_eqty = [], 0.0, 0.0, 0.0
    today = datetime.now(timezone.utc).date()
    d = date.fromisoformat(launch)
    while d <= today:
        ds = d.isoformat()
        eq, et = ff(vwap, vwap_keys, ds), ff(eth, eth_keys, ds)
        if eq and et:
            P = et / eq
            a0, a1 = amounts(pos_L, P, Pa, Pb)
            a0 /= 1e18
            a1 /= 1e18
            in_range = Pa <= P <= Pb
            if in_range:
                sh = share_on(ds)
                fees_hist += vol_day.get(ds, 0.0) * FEE * sh      # USD at the time of each trade
                cum_eth += fee_eth_day.get(ds, 0.0) * sh
                cum_eqty += fee_eqty_day.get(ds, 0.0) * sh
            series.append({"date": ds, "pos_value": round(a0 * et + a1 * eq, 2),
                           "hodl_value": round(dep_eth * et + dep_eqty * eq, 2),
                           "fees_cum": round(cum_eth * et + cum_eqty * eq, 2),   # fee tokens at this day's prices
                           "fee_eth_cum": cum_eth, "fee_eqty_cum": cum_eqty,      # fee tokens earned so far
                           "eth": round(a0, 6), "eqty": round(a1, 2), "in_range": in_range})
        d += timedelta(days=1)

    # Current state, one price basis: ETH/USD (latest daily) and EQTY/USD = ETH/USD / pool price.
    et_now = ff(eth, eth_keys, today.isoformat())
    eq_now = ff(vwap, vwap_keys, today.isoformat())
    last = series[-1]
    oc = onchain_position(tlo, thi)
    if oc and oc["owner"].lower() != POSITION:
        print(f"[lp] WARNING position NFT #{TOKEN_ID} now owned by {oc['owner']}", file=sys.stderr)
        WARNINGS.append(f"lp: position NFT #{TOKEN_ID} is now owned by {oc['owner']}, not the DAO wallet")
    ft = None
    if oc:
        try:
            ft = fee_totals(oc, today.isoformat())
        except Exception as exc:          # never lose the LP section over this; fall back to uncollected
            print(f"[lp] fee totals failed: {exc}", file=sys.stderr)
            WARNINGS.append("lp: total fees since deposit unavailable – showing uncollected fees only")
    if oc and et_now:
        eq_now = et_now / oc["P"]
        now_eth, now_eqty = oc["eth"], oc["eqty"]
        now_src = "on-chain (Uniswap v4 position)"
        if ft and ft["status"] == "ok":
            fee_eth, fee_eqty, fees_src = ft["total_eth"], ft["total_eqty"], "on-chain (earned since deposit)"
        else:
            fee_eth, fee_eqty, fees_src = oc["fee_eth"], oc["fee_eqty"], "on-chain (uncollected)"
    else:
        live = live_reserves()
        if live:
            now_eth, now_eqty, _ = live
            now_src = "live pool reserves"
        else:
            now_eth, now_eqty = last["eth"], last["eqty"]
            now_src = "model"
        fee_eth, fee_eqty, fees_src = cum_eth, cum_eqty, "model"
    # Calibrate the modelled daily fee build-up to the on-chain totals (model is within ~0.1%),
    # so the cumulative fee line ends exactly at the fees read on-chain.
    sc_eth = fee_eth / cum_eth if cum_eth else 1.0
    sc_eqty = fee_eqty / cum_eqty if cum_eqty else 1.0
    for r in series:
        r["fee_eth_cum"] = round(r["fee_eth_cum"] * sc_eth, 6)
        r["fee_eqty_cum"] = round(r["fee_eqty_cum"] * sc_eqty, 2)
    pos_val = round(now_eth * et_now + now_eqty * eq_now, 2) if (et_now and eq_now) else last["pos_value"]
    fees_now = round(fee_eth * et_now + fee_eqty * eq_now, 2) if (et_now and eq_now) else last["fees_cum"]
    hodl_now = round(dep_eth * et_now + dep_eqty * eq_now, 2) if (et_now and eq_now) else last["hodl_value"]
    il = round(pos_val - hodl_now, 2)

    # keep the chart's last point consistent with the current figures
    last.update({"pos_value": pos_val, "hodl_value": hodl_now, "fees_cum": fees_now,
                 "eth": round(now_eth, 6), "eqty": round(now_eqty, 2)})

    kpis = {
        "owner": OWNER, "wallet": POSITION, "tick_lower": tlo, "tick_upper": thi,
        "full_range": tlo <= -887000 and thi >= 887000,
        "deposit_date": launch, "deposit_eth": round(dep_eth, 4), "deposit_eqty": round(dep_eqty, 2),
        "deposit_usd": round(deposit_usd, 2), "deposit_source": "on-chain transfers",
        "now_eth": round(now_eth, 4), "now_eqty": round(now_eqty, 2),
        "position_value_usd": round(pos_val, 2), "now_source": now_src,
        "hodl_value_usd": hodl_now, "impermanent_loss_usd": il,
        "fees_usd": fees_now, "fees_eth": round(fee_eth, 4), "fees_eqty": round(fee_eqty, 0),
        "fees_source": fees_src, "fees_hist_usd": round(fees_hist, 2),
        "fees_model_eth": round(cum_eth, 4), "fees_model_eqty": round(cum_eqty, 0),
        "eth_usd": round(et_now, 2) if et_now else None, "eqty_usd": eq_now,
        "position_nft": TOKEN_ID,
        "fees_status": (ft or {}).get("status", "model"),
        "fees_collected_eth": round(ft["collected_eth"], 4) if ft and ft["status"] == "ok" else None,
        "fees_collected_eqty": round(ft["collected_eqty"], 0) if ft and ft["status"] == "ok" else None,
        "fees_uncollected_eth": round(ft["uncollected_eth"], 4) if ft and ft["status"] == "ok" else None,
        "fees_uncollected_eqty": round(ft["uncollected_eqty"], 0) if ft and ft["status"] == "ok" else None,
        "net_vs_deposit_usd": round(pos_val + fees_now - deposit_usd, 2),
        "net_vs_hodl_usd": round(pos_val + fees_now - hodl_now, 2),
        "return_pct": round((pos_val + fees_now - deposit_usd) / deposit_usd * 100, 1) if deposit_usd else None,
        "in_range_now": bool(Pa <= (et_now / eq_now) <= Pb) if (et_now and eq_now) else last["in_range"],
    }
    return {"kpis": kpis, "series": series}


def update(now_iso):
    today = datetime.now(timezone.utc).date()
    events = sync_modliq(today)
    data = compute(events)
    (OUT / "lp.json").write_text(json.dumps({"updated_at": now_iso, **data}, indent=1))
    k = data["kpis"]
    # The main pool's liquidity is exactly the DAO position (sole LP): replace the GeckoTerminal
    # estimate in market.json with the on-chain value so every page shows the same number.
    if str(k.get("now_source", "")).startswith("on-chain"):
        try:
            mp = OUT / "market.json"
            m = json.loads(mp.read_text())
            m.setdefault("kpis", {})["liquidity_usd"] = k["position_value_usd"]
            m["kpis"]["liquidity_source"] = "on-chain (Uniswap v4 position)"
            mp.write_text(json.dumps(m, indent=1))
        except Exception as exc:
            print(f"[lp] could not update market.json liquidity: {exc}", file=sys.stderr)
    print(f"[lp] lp.json: value ${k['position_value_usd']:,.0f}, fees ${k['fees_usd']:,.0f} ({k['fees_source']}), "
          f"vs HODL ${k['net_vs_hodl_usd']:,.0f}", flush=True)
    return data


if __name__ == "__main__":
    res = update(datetime.now(timezone.utc).isoformat(timespec="seconds"))
    print("LPJSON_START")
    print(json.dumps({"kpis": res["kpis"], "series": res["series"]}, separators=(",", ":")))
    print("LPJSON_END")
