"""Checks run before the site is published (update.yml and pages.yml).

1. Data files: present, valid JSON (no NaN/Infinity), key figures plausible.
2. Pages: JavaScript syntax (node --check) and a render smoke test with the real data.
Exit code 1 on any problem, so the workflow stops and the previous version stays online.
"""
import json
import math
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SITE, DATA = ROOT / "site", ROOT / "site" / "data"
problems: list[str] = []


def bad_const(c):
    raise ValueError(f"invalid JSON constant {c}")


def load(name, required=True):
    f = DATA / f"{name}.json"
    if not f.exists():
        if required:
            problems.append(f"{name}.json missing")
        return None
    try:
        return json.loads(f.read_text(), parse_constant=bad_const)
    except Exception as exc:
        problems.append(f"{name}.json unreadable: {exc}")
        return None


def check(cond, msg):
    if not cond:
        problems.append(msg)


def num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


supply = load("supply")
if supply:
    ts = (supply.get("rows") or [{}])[0].get("total_supply")
    check(num(ts) and 1e8 < ts <= 5e8, f"supply: total_supply implausible ({ts})")

top = load("top_holders")
if top:
    rows = top.get("rows") or []
    check(len(rows) == 50, f"top_holders: {len(rows)} rows instead of 50")
    check(all(str(r.get("address", "")).startswith("0x") for r in rows), "top_holders: address missing")
    check(all(num(r.get("pct_of_supply")) for r in rows), "top_holders: pct_of_supply not numeric")
    if rows:
        check(num(rows[-1].get("cumulative_pct")) and 0 < rows[-1]["cumulative_pct"] <= 100.5,
              f"top_holders: cumulative_pct implausible ({rows[-1].get('cumulative_pct')})")

market = load("market")
if market:
    k = market.get("kpis") or {}
    check(num(k.get("price_usd")) and k["price_usd"] > 0, f"market: price_usd implausible ({k.get('price_usd')})")
    ph = market.get("price_history") or []
    check(len(ph) > 30, "market: price_history too short")
    if ph:
        age = (datetime.now(timezone.utc).date() - datetime.fromisoformat(ph[-1]["date"]).date()).days
        check(age <= 3, f"market: price_history ends {age} days ago")

lp = load("lp")
if lp:
    k = lp.get("kpis") or {}
    for key in ("position_value_usd", "fees_usd", "hodl_value_usd", "net_vs_hodl_usd", "now_eth", "now_eqty", "eth_usd", "eqty_usd"):
        check(num(k.get(key)), f"lp: {key} missing or not numeric ({k.get(key)})")
    check(num(k.get("position_value_usd")) and k["position_value_usd"] > 0, "lp: position value not positive")
    check(num(k.get("fees_usd")) and k["fees_usd"] >= 0, "lp: negative fees")
    s = lp.get("series") or []
    check(len(s) > 30 and all("fee_eth_cum" in r for r in s[-3:]), "lp: series too short or without fee tokens")

perf = load("performance", required=False)
if perf:
    pr = perf.get("price") or {}
    check(num(pr.get("eqty_usd")) and 1e-7 < pr["eqty_usd"] < 1, f"performance: price implausible ({pr.get('eqty_usd')})")
    check(num(pr.get("eth_usd")) and 100 < pr["eth_usd"] < 100000, f"performance: ETH/USD implausible ({pr.get('eth_usd')})")
    for c in perf.get("changes") or []:
        for key in ("usd_pct", "eth_pct"):
            v = c.get(key)
            check(v is None or (num(v) and -100 < v < 10000), f"performance: {c.get('days')}d {key} implausible ({v})")
    check(len(perf.get("closes") or []) >= 8, "performance: fewer than 8 daily closes")
    imp = perf.get("impact")
    if imp:
        rows = imp.get("rows") or []
        check(len(rows) == 4, f"performance: {len(rows)} quote rows instead of 4")
        for r in rows:
            check(num(r.get("buy_receive_eqty")) and r["buy_receive_eqty"] > 0 and num(r.get("sell_receive_usd"))
                  and r["sell_receive_usd"] > 0, f"performance: empty quote for ${r.get('usd')}")
            check(num(r.get("buy_cost_pct")) and 0 < r["buy_cost_pct"] < 100 and num(r.get("sell_cost_pct"))
                  and 0 < r["sell_cost_pct"] < 100, f"performance: cost implausible for ${r.get('usd')}")
            for key in ("buy_move_pct", "sell_move_pct"):
                check(r.get(key) is None or num(r[key]), f"performance: {key} not numeric")

for name in ("holder_growth", "holder_metrics", "daily_transfers", "monthly_volume", "whales", "labels", "meta"):
    load(name)
load("gate", required=False)
gd = load("gate_depth", required=False)
if gd:
    lt = gd.get("latest") or {}
    check(num(lt.get("mid")) and 1e-7 < lt["mid"] < 1, f"gate_depth: mid implausible ({lt.get('mid')})")
    check(num(lt.get("spread_pct")) and 0 <= lt["spread_pct"] < 100, f"gate_depth: spread implausible ({lt.get('spread_pct')})")
    for key in ("bid_2", "ask_2", "bid_10", "ask_10"):
        check(num(lt.get(key)) and lt[key] >= 0, f"gate_depth: {key} not numeric")
    check(len(gd.get("trades") or []) == 4, "gate_depth: expected 4 trade sizes")
load("holder_distribution", required=False)

# JavaScript: syntax + render smoke test
node = "node"
# the price performance block only renders when performance.json exists (it is optional)
perf_ids = ["d-ch1", "d-ch7", "d-ch30", "d-impact", "d-asof"] if perf else []
perf_ids += ["gd-kpis", "gd-bands", "gd-trades"] if gd else []
pages = [(SITE / "index.html", ["k-supply", "k-holders", "k-top50", "m-price", "m-fdv", "lp-kpis", *perf_ids]),
         (SITE / "mini" / "index.html", [])]
for page, required in pages:
    if not page.exists():
        problems.append(f"{page.relative_to(ROOT)} missing")
        continue
    js = "\n".join(re.findall(r"<script>([\s\S]*?)</script>", page.read_text()))
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as tmp:
        tmp.write(js)
    r = subprocess.run([node, "--check", tmp.name], capture_output=True, text=True)
    if r.returncode:
        problems.append(f"{page.relative_to(ROOT)}: JavaScript syntax error\n{r.stderr.strip()[:500]}")
        continue
    r = subprocess.run([node, str(ROOT / "tests" / "render_smoke.mjs"), str(page), *required],
                       capture_output=True, text=True, timeout=60)
    print(r.stdout.strip())
    if r.returncode:
        problems.append(r.stderr.strip()[:1500])

# Search and link previews: tags present, the preview image and every sitemap page exist
BASE = "https://mdrx92.github.io/eqty-dashboard/"
for page in (SITE / "index.html", SITE / "mini" / "index.html"):
    html = page.read_text() if page.exists() else ""
    for tag in ('name="description"', 'rel="canonical"', 'property="og:title"', 'property="og:image"'):
        check(tag in html, f"{page.relative_to(ROOT)}: {tag} missing")
    for img in re.findall(r'property="og:image" content="([^"]+)"', html):
        check(img.startswith(BASE) and (SITE / img[len(BASE):]).is_file(), f"preview image not found: {img}")
sitemap = SITE / "sitemap.xml"
locs = re.findall(r"<loc>([^<]+)</loc>", sitemap.read_text()) if sitemap.exists() else []
check(bool(locs), "sitemap.xml missing or empty")
for loc in locs:
    check(loc.startswith(BASE) and (SITE / loc[len(BASE):] / "index.html").is_file(), f"sitemap page not found: {loc}")

if problems:
    print("SITE CHECK FAILED – not publishing:\n- " + "\n- ".join(problems))
    sys.exit(1)
print("site check ok")
