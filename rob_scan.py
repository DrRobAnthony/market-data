"""Rob's rule set (PAPER MODE) + 50/200 moving-average alerts.

ENTRY ping (all must be true today, and not all true yesterday):
  RSI(14) below 30 and rising (today > yesterday), with the 50-day average above the 200-day average.
  (ADX > 25 and 5-day-over-20-day momentum were tested and removed: no measurable benefit, half the signals.)
  Logged as a paper trade, held 20 trading days, scored after 0.2% costs against the average of its group
  (stocks or crypto) over the same dates.
50/200 ALERTS (for stocks and crypto you HOLD, plus every open paper position):
  'approaching' = 50-day still above 200-day but gap under 1% and shrinking; 'crossed' = 50-day just fell below 200-day.
  List what you hold in data/holdings.json: {"holdings": ["AAPL", "BTC"]}.
"""
import csv, json
from pathlib import Path
from collections import Counter

DATA = Path("data")
HOLD = 20; COST = 0.002; MAX_POSITION_PCT = 10.0


def load(sym):
    p = DATA / f"{sym}.csv"
    if not p.exists():
        return None
    out = []
    with p.open() as f:
        for r in csv.DictReader(f):
            try:
                out.append((r["date"], float(r["high"]), float(r["low"]), float(r["close"])))
            except (ValueError, KeyError):
                pass
    return out if len(out) > 260 else None


def wilder(vals, n=14):
    out = []; a = None
    for v in vals:
        a = v if a is None else a + (v - a) / n
        out.append(a)
    return out


def indicators(r):
    c = [x[3] for x in r]; h = [x[1] for x in r]; l = [x[2] for x in r]
    up = [0] + [max(c[i] - c[i-1], 0) for i in range(1, len(c))]
    dn = [0] + [max(c[i-1] - c[i], 0) for i in range(1, len(c))]
    au, ad = wilder(up), wilder(dn)
    rsi = [100 - 100 / (1 + (u / d if d else 1e9)) for u, d in zip(au, ad)]
    tr = [h[0] - l[0]] + [max(h[i] - l[i], abs(h[i] - c[i-1]), abs(l[i] - c[i-1])) for i in range(1, len(c))]
    pdm = [0] + [max(h[i] - h[i-1], 0) if (h[i] - h[i-1]) > (l[i-1] - l[i]) else 0 for i in range(1, len(c))]
    mdm = [0] + [max(l[i-1] - l[i], 0) if (l[i-1] - l[i]) > (h[i] - h[i-1]) else 0 for i in range(1, len(c))]
    atr, sp, sm = wilder(tr), wilder(pdm), wilder(mdm)
    dx = []
    for a, p, m in zip(atr, sp, sm):
        pi, mi = (100 * p / a if a else 0), (100 * m / a if a else 0)
        dx.append(100 * abs(pi - mi) / (pi + mi) if (pi + mi) else 0)
    adx = wilder(dx)
    def sma(n):
        return [None] * (n - 1) + [sum(c[i - n + 1:i + 1]) / n for i in range(n - 1, len(c))]
    return {"c": c, "rsi": rsi, "adx": adx, "s50": sma(50), "s200": sma(200)}


def entry_ok(ix, i):
    if i < 205 or ix["s200"][i] is None:
        return False
    c = ix["c"]
    # simplified 2026-11-28: ADX and the short-vs-long momentum test added nothing measurable and halved the signals
    return ix["rsi"][i] < 30 and ix["rsi"][i] > ix["rsi"][i-1] and ix["s50"][i] > ix["s200"][i]


def main():
    wl = json.loads(Path("watchlist.json").read_text())
    groups = {"stock": wl.get("stocks", []), "crypto": wl.get("cryptos", [])}
    px = {}
    for g, syms in groups.items():
        for s in syms:
            r = load(s)
            if r:
                px[s] = (g, r)
    lastg = {g: Counter(r[-1][0] for gg, r in px.values() if gg == g).most_common(1)[0][0] for g in groups}
    last = max(lastg.values())
    hold_file = DATA / "holdings.json"
    holdings = set(json.loads(hold_file.read_text()).get("holdings", [])) if hold_file.exists() else set()
    fund_file = DATA / "fundamentals.json"
    fund = json.loads(fund_file.read_text()) if fund_file.exists() else None
    paper_file = DATA / "rob_paper.json"
    paper = json.loads(paper_file.read_text()) if paper_file.exists() else {"open": [], "closed": []}
    have = {(p["symbol"], p["date"]) for p in paper["open"] + paper["closed"]}
    new, alerts = [], []
    ix = {}
    for s, (g, r) in px.items():
        r = [x for x in r if x[0] <= lastg[g]]      # stocks and crypto each use their own latest trading day
        if not r or r[-1][0] != lastg[g]:
            continue
        ix[s] = (g, r, indicators(r))
    watch_for_cross = holdings | {p["symbol"] for p in paper["open"]}
    for s, (g, r, I) in ix.items():
        i = len(r) - 1
        day = r[i][0]
        if entry_ok(I, i) and not entry_ok(I, i - 1) and (s, day) not in have:
            st = "not_applicable" if g == "crypto" else ("unknown" if fund is None else (fund.get(s) or {}).get("status", "no_data"))
            new.append({"symbol": s, "group": g, "date": day, "entry": r[i][3], "rsi": round(I["rsi"][i], 1),
                        "adx": round(I["adx"][i], 1), "fundamentals": st,
                        "eligible": g == "crypto" or fund is None or st == "pass"})
        s50, s200 = I["s50"], I["s200"]
        if s in watch_for_cross and i >= 205 and s200[i] and s200[i-1] and s200[i-5]:
            gap = (s50[i] - s200[i]) / s200[i]; gap5 = (s50[i-5] - s200[i-5]) / s200[i-5]
            if s50[i] < s200[i] and s50[i-1] >= s200[i-1]:
                alerts.append({"symbol": s, "type": "crossed", "gap_pct": round(100 * gap, 2), "close": r[i][3]})
            elif 0 < gap < 0.01 and gap < gap5:
                alerts.append({"symbol": s, "type": "approaching", "gap_pct": round(100 * gap, 2), "close": r[i][3]})
    # close paper trades after HOLD bars
    still = []
    for p in paper["open"]:
        e = ix.get(p["symbol"]); 
        if not e: still.append(p); continue
        g, r, _ = e; dates = [x[0] for x in r]
        if p["date"] not in dates: still.append(p); continue
        j = dates.index(p["date"])
        if len(r) - 1 < j + HOLD: still.append(p); continue
        ret = r[j + HOLD][3] / p["entry"] - 1 - COST
        bm = []
        for s2, (g2, r2, _) in ix.items():
            if g2 != g: continue
            d2 = [x[0] for x in r2]
            if p["date"] in d2:
                k = d2.index(p["date"])
                if len(r2) - 1 >= k + HOLD: bm.append(r2[k + HOLD][3] / r2[k][3] - 1 - COST)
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
    (DATA / "rob_signals.json").write_text(json.dumps({
        "date": last, "paper_mode": True, "max_position_pct": MAX_POSITION_PCT,
        "pings": pings, "skipped_by_growth_screen": len(new) - len(pings),
        "ma_alerts": alerts, "holdings_tracked": sorted(holdings), "scoreboard": paper["summary"]}, indent=1))
    print(f"{last}: {len(new)} entries ({len(pings)} to ping), {len(alerts)} MA alerts, "
          f"{len(paper['open'])} open, {len(cl)} closed")


if __name__ == "__main__":
    main()
