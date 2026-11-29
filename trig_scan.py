"""Trigger scanner (PAPER MODE): MACD, Stochastic RSI, relative volume, volume momentum, Bollinger,
Fibonacci pullback, liquidity sweep. Plus market context (breadth, VIX, crypto Fear & Greed).

Every trigger that fires TODAY (and did not fire yesterday) is logged as a paper trade (hold 20 trading days,
0.2% costs) and scored against the average of its group (stocks / crypto) over the same dates, per trigger.
Pure Python, no extra packages.
"""
import csv, json, time, urllib.request
from collections import Counter
from pathlib import Path

DATA = Path("data")
HOLD = 20; COST = 0.002; MAX_PINGS = 12; MAX_POSITION_PCT = 10.0; BARS = 700

# 20-day return versus an ordinary day, stocks, from the 2011-2026 test (period 1 / period 2); +-0.2 to 0.8 margin of error
HIST = {
    "macd_up_below0": "+0.38% / +0.04%", "srsi_low_cross": "0.00% / -0.37%", "rvol_up": "-0.26% / +0.62%",
    "vol_momentum": "-0.26% / +0.85%", "boll_lower": "+0.30% / +0.55%", "fib_zone": "+0.55% / +0.05%",
    "sweep_low": "+0.24% / +0.24%"}
LABEL = {
    "macd_up_below0": "MACD crossed up (below zero line)", "srsi_low_cross": "Stochastic RSI crossed up from oversold (<20)",
    "rvol_up": "Relative volume 2x or more on an up day", "vol_momentum": "Rising volume with rising price (5-day volume 1.5x the 20-day)",
    "boll_lower": "Closed below the lower Bollinger Band", "fib_zone": "Pulled back to the Fibonacci 50-61.8% zone in an uptrend",
    "sweep_low": "Liquidity sweep: dipped under the 20-day low and closed back above it"}


def load(sym):
    p = DATA / f"{sym}.csv"
    if not p.exists():
        return None
    rows = []
    with p.open() as f:
        for r in csv.DictReader(f):
            try:
                rows.append((r["date"], float(r["high"]), float(r["low"]), float(r["close"]), float(r.get("volume") or 0)))
            except (ValueError, KeyError):
                pass
    return rows[-BARS:] if len(rows) >= 260 else None


def ema(x, n):
    a = 2 / (n + 1); out = []; e = None
    for v in x:
        e = v if e is None else e + a * (v - e); out.append(e)
    return out


def wilder(x, n=14):
    out = []; e = None
    for v in x:
        e = v if e is None else e + (v - e) / n; out.append(e)
    return out


def roll(x, n, f):
    return [None] * (n - 1) + [f(x[i - n + 1:i + 1]) for i in range(n - 1, len(x))]


def features(r):
    c = [x[3] for x in r]; h = [x[1] for x in r]; l = [x[2] for x in r]; v = [x[4] for x in r]
    n = len(c)
    macd = [a - b for a, b in zip(ema(c, 12), ema(c, 26))]; sig = ema(macd, 9)
    up = [0] + [max(c[i] - c[i-1], 0) for i in range(1, n)]; dn = [0] + [max(c[i-1] - c[i], 0) for i in range(1, n)]
    au, ad = wilder(up), wilder(dn)
    rsi = [100 - 100 / (1 + (a / b if b else 1e9)) for a, b in zip(au, ad)]
    rmin, rmax = roll(rsi, 14, min), roll(rsi, 14, max)
    srsi = [None if a is None or b == a else (x - a) / (b - a) for x, a, b in zip(rsi, rmin, rmax)]
    sv = [s if s is not None else 0.5 for s in srsi]
    K = [None] * 2 + [100 * sum(sv[i-2:i+1]) / 3 for i in range(2, n)]
    Dd = [None] * 2 + [None if K[i-2] is None or K[i-1] is None else (K[i-2] + K[i-1] + K[i]) / 3 for i in range(2, n)]
    ma20 = roll(c, 20, lambda w: sum(w) / 20)
    sd20 = roll(c, 20, lambda w: (sum((q - sum(w) / 20) ** 2 for q in w) / 20) ** 0.5)
    avgv = roll(v, 20, lambda w: sum(w) / 20); avgv5 = roll(v, 5, lambda w: sum(w) / 5)
    s200 = roll(c, 200, lambda w: sum(w) / 200)
    return dict(c=c, h=h, l=l, v=v, macd=macd, sig=sig, K=K, D=Dd, ma20=ma20, sd20=sd20, avgv=avgv, avgv5=avgv5, s200=s200)


def fire(F, i):
    """Which triggers are true on bar i."""
    c, h, l, v = F["c"], F["h"], F["l"], F["v"]
    t = {}
    t["macd_up_below0"] = F["macd"][i] > F["sig"][i] and F["macd"][i-1] <= F["sig"][i-1] and F["macd"][i] < 0
    K, D = F["K"], F["D"]
    t["srsi_low_cross"] = None not in (K[i], D[i], K[i-1], D[i-1]) and K[i] > D[i] and K[i-1] <= D[i-1] and K[i] < 20
    av = F["avgv"][i-1]
    rv = v[i] / av if av else 0
    t["rvol_up"] = rv >= 2 and c[i] > c[i-1]
    a5, a20 = F["avgv5"][i], F["avgv"][i]
    t["vol_momentum"] = bool(a20) and a5 > 1.5 * a20 and c[i] > c[i-5]
    lb = lambda j: F["ma20"][j] - 2 * F["sd20"][j] if F["ma20"][j] is not None else None
    t["boll_lower"] = lb(i) is not None and lb(i-1) is not None and c[i] < lb(i) and c[i-1] >= lb(i-1)
    w = c[i-59:i+1]; hh, ll = max(w), min(w)
    up200 = F["s200"][i] is not None and c[i] > F["s200"][i]
    ret = (hh - c[i]) / (hh - ll) if hh > ll else 0
    t["fib_zone"] = up200 and w.index(ll) < w.index(hh) and (hh - ll) / ll > 0.15 and 0.5 <= ret <= 0.618
    pl = min(l[i-20:i])
    t["sweep_low"] = l[i] < pl and c[i] > pl
    return t, rv


def fear_greed():
    try:
        req = urllib.request.Request("https://api.alternative.me/fng/?limit=2", headers={"User-Agent": "Mozilla/5.0"})
        d = json.load(urllib.request.urlopen(req, timeout=30))["data"]
        return {"value": int(d[0]["value"]), "label": d[0]["value_classification"], "prev": int(d[1]["value"])}
    except Exception as e:
        return {"error": str(e)[:120]}


def main():
    wl = json.loads(Path("watchlist.json").read_text())
    groups = {"stock": wl.get("stocks", []), "crypto": wl.get("cryptos", [])}
    px = {}
    today = time.strftime("%Y-%m-%d", time.gmtime())
    for g, syms in groups.items():
        for s in syms:
            r = load(s)
            if r and g == "crypto" and r[-1][0] >= today:
                r = r[:-1]          # today's crypto bar is still forming (24/7 market); use the last completed day
            if r: px[s] = (g, r)
    lastg = {g: Counter(r[-1][0] for gg, r in px.values() if gg == g).most_common(1)[0][0] for g in groups if any(gg == g for gg, _ in px.values())}
    fund_file = DATA / "fundamentals.json"
    fund = json.loads(fund_file.read_text()) if fund_file.exists() else None
    paper_file = DATA / "trig_paper.json"
    paper = json.loads(paper_file.read_text()) if paper_file.exists() else {"open": [], "closed": []}
    have = {(p["symbol"], p["date"], p["trigger"]) for p in paper["open"] + paper["closed"]}
    new, ix = [], {}
    above200 = above50 = nst = 0
    for s, (g, r) in px.items():
        r = [x for x in r if x[0] <= lastg[g]]
        if not r or r[-1][0] != lastg[g] or len(r) < 260: continue
        F = features(r); ix[s] = (g, r); i = len(r) - 1
        if g == "stock":
            nst += 1
            above200 += F["s200"][i] is not None and F["c"][i] > F["s200"][i]
            m50 = sum(F["c"][i-49:i+1]) / 50; above50 += F["c"][i] > m50
        now, rv = fire(F, i); before, _ = fire(F, i - 1)
        for k, on in now.items():
            if on and not before[k] and (s, r[i][0], k) not in have:
                st = "not_applicable" if g == "crypto" else ("unknown" if fund is None else (fund.get(s) or {}).get("status", "no_data"))
                new.append({"symbol": s, "group": g, "date": r[i][0], "trigger": k, "entry": r[i][3], "rvol": round(rv, 1),
                            "fundamentals": st, "eligible": g == "crypto" or fund is None or st == "pass"})
    # close paper trades
    still = []
    for p in paper["open"]:
        e = ix.get(p["symbol"])
        if not e: still.append(p); continue
        g, r = e; d = [x[0] for x in r]
        if p["date"] not in d: still.append(p); continue
        j = d.index(p["date"])
        if len(r) - 1 < j + HOLD: still.append(p); continue
        ret = r[j + HOLD][3] / p["entry"] - 1 - COST
        bm = []
        for s2, (g2, r2) in ix.items():
            if g2 != g: continue
            d2 = [x[0] for x in r2]
            if p["date"] in d2:
                k = d2.index(p["date"])
                if len(r2) - 1 >= k + HOLD: bm.append(r2[k + HOLD][3] / r2[k][3] - 1 - COST)
        p.update({"exit_date": r[j + HOLD][0], "ret_pct": round(100 * ret, 2),
                  "group_avg_pct": round(100 * sum(bm) / len(bm), 2) if bm else None})
        paper["closed"].append(p)
    paper["open"] = still + [dict(n, status="open") for n in new]
    board = {}
    for k in LABEL:
        cl = [x for x in paper["closed"] if x["trigger"] == k and x.get("group_avg_pct") is not None]
        if cl:
            a = sum(x["ret_pct"] for x in cl) / len(cl); b = sum(x["group_avg_pct"] for x in cl) / len(cl)
            board[k] = {"n": len(cl), "avg_ret_pct": round(a, 2), "group_avg_pct": round(b, 2), "excess_pct": round(a - b, 2)}
    paper["summary"] = board
    paper_file.write_text(json.dumps(paper, indent=1))
    pings = sorted([n for n in new if n["eligible"]], key=lambda n: -n["rvol"])[:MAX_PINGS]
    vix = json.loads((DATA / "vix.json").read_text()) if (DATA / "vix.json").exists() else {}
    fg = fear_greed()
    breadth200 = round(100 * above200 / nst, 1) if nst else None
    breadth50 = round(100 * above50 / nst, 1) if nst else None
    zone = []
    if breadth200 is not None and breadth200 < 30: zone.append(f"only {breadth200}% of watchlist stocks are above their 200-day average")
    if vix.get("ok") and vix.get("close", 0) >= 30: zone.append(f"VIX is {vix['close']}")
    if fg.get("value") is not None and fg["value"] <= 25: zone.append(f"crypto Fear & Greed is {fg['value']} ({fg['label']})")
    (DATA / "trig_signals.json").write_text(json.dumps({
        "date": max(lastg.values()), "paper_mode": True, "max_position_pct": MAX_POSITION_PCT,
        "context": {"breadth_above_200d_pct": breadth200, "breadth_above_50d_pct": breadth50,
                    "vix": vix.get("close"), "crypto_fear_greed": fg, "fear_zone_notes": zone,
                    "breadth_history_note": "Stocks, 2011-2026: when under 30% of stocks were above their 200-day, the average stock gained about +4.6% (2011-21) / +2.1% (2022-26) over the next 20 days, versus about +0.8-0.9% when over 70% were above. Few separate episodes, and today's watchlist is survivors."},
        "pings": pings, "skipped_by_growth_screen": len(new) - len([n for n in new if n["eligible"]]),
        "total_new": len(new), "labels": LABEL, "history_vs_ordinary_day": HIST, "scoreboard": board}, indent=1))
    print(f"{max(lastg.values())}: {len(new)} trigger hits ({len(pings)} to ping); breadth200={breadth200}% breadth50={breadth50}% ; F&G={fg}")


if __name__ == "__main__":
    main()
