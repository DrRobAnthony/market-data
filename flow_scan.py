"""Top-down flowchart entry (PAPER MODE), from Rob's 'Top-Down Stock Screening & Entry Flowchart'.

All of these must be true on the latest bar:
  1. Price above a flat-or-rising 200-day average (200-day today >= its value 20 days ago)
  2. 20-day average above the 200-day average
  3. 14-day RSI between 40 and 70
  4. Stochastic RSI crossover: %K crosses above %D today, after %K was below 20 within the last 5 bars
  5. Volume today above its 20-day average (strong-volume version, 1.5x, is flagged separately)
Logged as a paper trade, held 20 trading days, scored after 0.2% costs against the group (stocks / crypto)
average over the same dates. A stop-loss is NOT part of the tested rule; reference stats are written for context.
Stocks must also pass the growth screen (revenue and profit up every year) to be emailed.
Pure Python.
"""
import csv, json
from pathlib import Path
from collections import Counter

DATA = Path("data")
HOLD = 20; COST = 0.002; MAX_POSITION_PCT = 10.0; DEDUPE_DAYS = 30

HISTORY = ("Tested on 15 years of watchlist stocks (20-day return versus an ordinary day, 2011-21 / 2022-26): "
           "-0.13% (+-0.19) / +0.26% (+-0.43) with volume above average; -0.27% / +0.81% (+-0.9) with volume 1.5x or more. "
           "Inside the margin of error, so no edge is proven. Crypto: under 2 years of data, one bear market, too thin to judge.")
STOP_NOTE = ("Reference only (not part of the tested rule): a 10% stop-loss on these setups cut the worst loss from about -31% to -10% "
             "and lowered the average 20-day return by about 0.3%; stopped out 12% (2011-21) and 20% (2022-26) of the time.")


def load(sym):
    p = DATA / f"{sym}.csv"
    if not p.exists():
        return None
    out = []
    with p.open() as f:
        for r in csv.DictReader(f):
            try:
                out.append((r["date"], float(r["close"]), float(r.get("volume") or 0)))
            except (ValueError, KeyError):
                pass
    return out if len(out) > 260 else None


def wilder(vals, n=14):
    out = []; a = None
    for v in vals:
        a = v if a is None else a + (v - a) / n
        out.append(a)
    return out


def sma(x, n):
    out = [None] * len(x)
    for i in range(n - 1, len(x)):
        w = x[i - n + 1:i + 1]
        if None in w: continue
        out[i] = sum(w) / n
    return out


def ind(r):
    c = [x[1] for x in r]; v = [x[2] for x in r]
    up = [0] + [max(c[i] - c[i-1], 0) for i in range(1, len(c))]
    dn = [0] + [max(c[i-1] - c[i], 0) for i in range(1, len(c))]
    au, ad = wilder(up), wilder(dn)
    rsi = [100 - 100 / (1 + (u / d if d else 1e9)) for u, d in zip(au, ad)]
    st = [None] * len(c)
    for i in range(13, len(c)):
        w = rsi[i - 13:i + 1]; lo, hi = min(w), max(w)
        st[i] = (rsi[i] - lo) / (hi - lo) * 100 if hi > lo else None
    k = sma(st, 3); d = sma(k, 3)
    return {"c": c, "v": v, "rsi": rsi, "k": k, "d": d, "s20": sma(c, 20), "s200": sma(c, 200)}


def signal(I, i):
    """returns (ok, strong_volume)"""
    if i < 230: return False, False
    c, s20, s200, rsi, k, d, v = I["c"], I["s20"], I["s200"], I["rsi"], I["k"], I["d"], I["v"]
    if None in (s20[i], s200[i], s200[i-20], k[i], d[i], k[i-1], d[i-1]): return False, False
    if not (c[i] > s200[i] and s200[i] >= s200[i-20]): return False, False
    if not s20[i] > s200[i]: return False, False
    if not 40 <= rsi[i] <= 70: return False, False
    ks = [x for x in k[i-4:i+1] if x is not None]
    if not (k[i] > d[i] and k[i-1] <= d[i-1] and min(ks) < 20): return False, False
    base = sum(v[i-20:i]) / 20
    if base <= 0 or v[i] <= base: return False, False
    return True, v[i] > 1.5 * base


def main():
    wl = json.loads(Path("watchlist.json").read_text())
    groups = {"stock": wl.get("stocks", []), "crypto": wl.get("cryptos", [])}
    px = {}
    for g, syms in groups.items():
        for s in syms:
            r = load(s)
            if r: px[s] = (g, r)
    lastg = {g: Counter(r[-1][0] for gg, r in px.values() if gg == g).most_common(1)[0][0] for g in groups}
    last = max(lastg.values())
    fund_file = DATA / "fundamentals.json"
    fund = json.loads(fund_file.read_text()) if fund_file.exists() else None
    paper_file = DATA / "flow_paper.json"
    paper = json.loads(paper_file.read_text()) if paper_file.exists() else {"open": [], "closed": []}
    recent = {}
    for p in paper["open"] + paper["closed"]:
        recent[p["symbol"]] = max(recent.get(p["symbol"], ""), p["date"])
    ix, new = {}, []
    for s, (g, r) in px.items():
        r = [x for x in r if x[0] <= lastg[g]]
        if not r or r[-1][0] != lastg[g]: continue
        ix[s] = (g, r, ind(r))
    from datetime import date
    for s, (g, r, I) in ix.items():
        i = len(r) - 1; day = r[i][0]
        ok, strong = signal(I, i)
        if not ok: continue
        if s in recent and (date.fromisoformat(day) - date.fromisoformat(recent[s])).days < DEDUPE_DAYS: continue
        st = "not_applicable" if g == "crypto" else ("unknown" if fund is None else (fund.get(s) or {}).get("status", "no_data"))
        new.append({"symbol": s, "group": g, "date": day, "entry": r[i][1], "rsi": round(I["rsi"][i], 1),
                    "stoch_k": round(I["k"][i], 1), "strong_volume": strong, "fundamentals": st,
                    "eligible": g == "crypto" or fund is None or st == "pass"})
    still = []
    for p in paper["open"]:
        e = ix.get(p["symbol"])
        if not e: still.append(p); continue
        g, r, _ = e; dates = [x[0] for x in r]
        if p["date"] not in dates: still.append(p); continue
        j = dates.index(p["date"])
        if len(r) - 1 < j + HOLD: still.append(p); continue
        ret = r[j + HOLD][1] / p["entry"] - 1 - COST
        bm = []
        for s2, (g2, r2, _) in ix.items():
            if g2 != g: continue
            d2 = [x[0] for x in r2]
            if p["date"] in d2:
                k2 = d2.index(p["date"])
                if len(r2) - 1 >= k2 + HOLD: bm.append(r2[k2 + HOLD][1] / r2[k2][1] - 1 - COST)
        p.update({"exit_date": r[j + HOLD][0], "ret_pct": round(100 * ret, 2),
                  "group_avg_pct": round(100 * sum(bm) / len(bm), 2) if bm else None})
        paper["closed"].append(p)
    paper["open"] = still + [dict(n, status="open") for n in new]
    cl = [x for x in paper["closed"] if x.get("group_avg_pct") is not None]
    summ = {"n": len(cl)}
    if cl:
        summ.update({"avg_ret_pct": round(sum(x["ret_pct"] for x in cl) / len(cl), 2),
                     "win_pct": round(100 * sum(x["ret_pct"] > 0 for x in cl) / len(cl), 1),
                     "group_avg_pct": round(sum(x["group_avg_pct"] for x in cl) / len(cl), 2)})
        summ["excess_pct"] = round(summ["avg_ret_pct"] - summ["group_avg_pct"], 2)
    paper["summary"] = dict(summ, open_positions=len(paper["open"]), updated=last)
    paper_file.write_text(json.dumps(paper, indent=1))
    pings = [n for n in new if n["eligible"]]
    (DATA / "flow_signals.json").write_text(json.dumps({
        "date": last, "paper_mode": True, "max_position_pct": MAX_POSITION_PCT, "pings": pings,
        "skipped_by_growth_screen": len(new) - len(pings), "history": HISTORY, "stop_note": STOP_NOTE,
        "scoreboard": paper["summary"]}, indent=1))
    print(f"{last}: {len(new)} flowchart entries ({len(pings)} to ping), {len(paper['open'])} open, {len(cl)} closed")


if __name__ == "__main__":
    main()
