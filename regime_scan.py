"""Weekly 13-check market backdrop (runs Sunday morning). Context only: it does not time any single stock or coin.

Checks come from Rob's 'Weekly Monitoring Dashboard' (Altcoin Pro report). The bullish/bearish thresholds are that
report's own judgment calls and are UNTESTED unless regime_backtest.json says otherwise. Each check is scored
+1 bullish, -1 bearish, 0 neutral, or n/a when no free data feed exists (#2 ETF flows, #7 Fed path pricing).

  python regime_scan.py            live run  -> data/regime.json
  python regime_scan.py backtest   history test -> data/regime_backtest.json
"""
import io, json, os, signal, sys, time, urllib.request
from pathlib import Path
import numpy as np
import pandas as pd

DATA = Path("data")
UA = {"User-Agent": "Mozilla/5.0 (personal data pipeline)"}
FAVORABLE_NET = 0.40        # (bullish - bearish) / available checks
UNFAVORABLE_NET = -0.40

NAMES = {1: "BTC price vs its 20-week trend", 2: "Spot ETF flows", 3: "Stablecoin supply", 4: "10-year real yield",
         5: "10-year and 30-year yields", 6: "High-yield credit spreads", 7: "Fed path pricing",
         8: "Dollar (DXY)", 9: "2-year yield vs fed funds rate", 10: "Realized price / MVRV",
         11: "Net liquidity (Fed balance sheet - TGA - reverse repo)", 12: "Fed funds rate", 13: "Realized cap, 30-day change"}


def http(url, timeout=60, tries=2):
    last = None
    def _alarm(*_): raise TimeoutError("hard 100s limit")
    t0 = time.time()
    for i in range(tries):
        try:
            signal.signal(signal.SIGALRM, _alarm); signal.alarm(100)
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
                b = r.read()
            print(f"  fetched {url[:80]} in {time.time()-t0:.0f}s", flush=True)
            return b
        except Exception as e:
            last = e; time.sleep(3)
        finally:
            signal.alarm(0)
    print(f"  FAILED {url[:80]}: {last}", flush=True)
    raise RuntimeError(f"{url}: {last}")


def treasury(kind, col):
    """US Treasury daily CSV (FRED is blocked from GitHub's servers). kind: nominal | real"""
    typ = "daily_treasury_yield_curve" if kind == "nominal" else "daily_treasury_real_yield_curve"
    parts = []
    for y in range(2010, pd.Timestamp.utcnow().year + 1):
        url = (f"https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/{y}/all"
               f"?type={typ}&field_tdr_date_value={y}&page&_format=csv")
        try: df = pd.read_csv(io.BytesIO(http(url, timeout=40, tries=1)))
        except Exception: continue
        cols = {c.strip().upper(): c for c in df.columns}
        if col.upper() not in cols: continue
        parts.append(pd.Series(pd.to_numeric(df[cols[col.upper()]], errors="coerce").values,
                               index=pd.to_datetime(df.iloc[:, 0], format="%m/%d/%Y")))
    s = pd.concat(parts).dropna().sort_index()
    return s[~s.index.duplicated()]


def effr():
    t1 = pd.Timestamp.utcnow().tz_localize(None).date()
    js = json.loads(http(f"https://markets.newyorkfed.org/api/rates/unsecured/effr/search.json?startDate=2016-04-01&endDate={t1}", timeout=60))
    d = {pd.to_datetime(x["effectiveDate"]): float(x["percentRate"]) for x in js["refRates"]}
    return pd.Series(d).sort_index()


def yahoo(sym, rng="max", adj=False):
    js = json.loads(http(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range={rng}&interval=1d"))["chart"]["result"][0]
    vals = js["indicators"]["adjclose"][0]["adjclose"] if adj else js["indicators"]["quote"][0]["close"]
    return pd.Series(vals, index=pd.to_datetime(js["timestamp"], unit="s").normalize()).dropna()


def fred_api(sid, key):
    """Official FRED data service (the website is blocked from GitHub's servers; the API is not). Needs FRED_API_KEY."""
    js = json.loads(http(f"https://api.stlouisfed.org/fred/series/observations?series_id={sid}&api_key={key}"
                         f"&file_type=json&observation_start=2010-01-01", timeout=60))
    d = {pd.to_datetime(o["date"]): float(o["value"]) for o in js["observations"] if o["value"] not in (".", "")}
    return pd.Series(d).sort_index()


def coinmetrics():
    url = ("https://community-api.coinmetrics.io/v4/timeseries/asset-metrics?assets=btc&metrics=PriceUSD,CapMVRVCur,CapMrktCurUSD"
           "&frequency=1d&start_time=2010-07-18&page_size=10000")
    rows = []
    while url:
        js = json.loads(http(url, timeout=90))
        rows += js.get("data", [])
        url = js.get("next_page_url")
    df = pd.DataFrame(rows)
    df.index = pd.to_datetime(df["time"]).dt.tz_localize(None).dt.normalize()
    return {k: pd.to_numeric(df[k], errors="coerce").dropna() for k in ("PriceUSD", "CapMVRVCur", "CapMrktCurUSD") if k in df}


def stables():
    js = json.loads(http("https://stablecoins.llama.fi/stablecoincharts/all", timeout=90))
    vals = {pd.to_datetime(int(x["date"]), unit="s"): float((x.get("totalCirculatingUSD") or x.get("totalCirculating") or {}).get("peggedUSD", 0)) for x in js}
    s = pd.Series(vals).sort_index(); return s[s > 0]


def dxy():
    return yahoo("DX-Y.NYB"), "DX-Y.NYB (Yahoo)"


def at(s, t, back=0):
    x = s[:t - pd.Timedelta(days=back)]
    return float(x.iloc[-1]) if len(x) else None


def fresh(s, t, days=21):
    x = s[:t]
    return len(x) > 0 and (t - x.index[-1]).days <= days


def sgn(v, up, dn):
    return 1 if up(v) else (-1 if dn(v) else 0)


def check_states(t, S, detail=False):
    """returns {n: (state, text)} as of date t"""
    o = {}
    def put(n, fn):
        try: o[n] = fn()
        except Exception as e: o[n] = (None, f"n/a ({type(e).__name__})")
    def btc():
        p = S["btc"]; x = p[:t]
        if not fresh(p, t, 7) or len(x) < 150: return (None, "n/a (stale or short data)")
        c = float(x.iloc[-1]); sma = float(x.iloc[-140:].mean()); ch = c / float(x.iloc[-29]) - 1
        st = 1 if (c > sma and ch > 0) else (-1 if (c < sma and ch < 0) else 0)
        return (st, f"${c:,.0f}; 20-week average ${sma:,.0f}; 4-week change {100*ch:+.1f}%")
    def stable():
        s = S["stable"]
        if not fresh(s, t, 10): return (None, "n/a (stale)")
        ch = at(s, t) / at(s, t, 28) - 1
        return (sgn(ch, lambda v: v > 0.003, lambda v: v < -0.003), f"${at(s,t)/1e9:,.1f}B; 4-week change {100*ch:+.2f}%")
    def real():
        s = S["DFII10"]; v, c4 = at(s, t), at(s, t) - at(s, t, 28)
        st = -1 if (v > 3.0 or c4 > 0.25) else (1 if (c4 < -0.10 and v <= 3.0) else 0)
        return (st, f"{v:.2f}%; 4-week change {c4:+.2f}")
    def yields():
        a, b = S["DGS10"], S["DGS30"]; v10, v30 = at(a, t), at(b, t); c10 = v10 - at(a, t, 28); c30 = v30 - at(b, t, 28)
        st = -1 if (v30 > 5.4 or c10 > 0.25) else (1 if (c10 < 0 and c30 < 0) else 0)
        return (st, f"10-year {v10:.2f}% ({c10:+.2f} in 4 weeks), 30-year {v30:.2f}% ({c30:+.2f})")
    def hy():
        if "hyspread" in S:
            sp = S["hyspread"]; v, c4 = at(sp, t), at(sp, t) - at(sp, t, 28)
            st = -1 if (v > 4.5 and c4 > 0.25) else (1 if (c4 < 0 and v < 4.5) else 0)
            return (st, f"{v:.2f}% (ICE BofA high-yield spread); 4-week change {c4:+.2f}")
        r = S["hyratio"]; v = at(r, t); c4 = v / at(r, t, 28) - 1; ma = float(r[:t].iloc[-100:].mean())
        st = 1 if (c4 > 0 and v > ma) else (-1 if (c4 < 0 and v < ma) else 0)
        return (st, f"junk-bond/Treasury total-return ratio (HYG/IEF, dividend-adjusted proxy for credit spreads) 4-week change {100*c4:+.1f}%, {'above' if v > ma else 'below'} its 20-week average")
    def dollar():
        s = S["dxy"]; v = at(s, t); c4 = v / at(s, t, 28) - 1
        if S["dxy_proxy"]:
            return (sgn(c4, lambda x: x < -0.01, lambda x: x > 0.01), f"proxy index {v:.1f}; 4-week change {100*c4:+.1f}%")
        return (sgn(v, lambda x: x < 103, lambda x: x > 106), f"{v:.1f}; 4-week change {100*c4:+.1f}%")
    def two():
        y, f = at(S["DGS2"], t), at(S["DFF"], t); c4 = y - at(S["DGS2"], t, 28)
        st = -1 if c4 > 0.25 else (1 if y < f else 0)
        return (st, f"2-year {y:.2f}% vs fed funds {f:.2f}%; 4-week change {c4:+.2f}")
    def mvrv():
        m = S["mvrv"]; v = at(m, t); price = at(S["btc"], t); rp = price / v if v else None
        return (sgn(v, lambda x: x > 1.0, lambda x: x < 0.75), f"MVRV {v:.2f}; realized price ${rp:,.0f}")
    def liq():
        L = S["netliq"]; v = at(L, t); ch = v / at(L, t, 28) - 1
        return (sgn(ch, lambda x: x > 0.005, lambda x: x < -0.005), f"${v/1e6:,.2f}tn; 4-week change {100*ch:+.1f}%")
    def ff():
        s = S["DFF"]; v = at(s, t); c8 = v - at(s, t, 56)
        return (1 if c8 <= 0.0 else (-1 if c8 > 0.1 else 0), f"{v:.2f}%; 8-week change {c8:+.2f}")
    def rcap():
        s = S["rcap"]; ch = at(s, t) / at(s, t, 30) - 1
        return (sgn(ch, lambda x: x > 0.002, lambda x: x < -0.002), f"30-day change {100*ch:+.1f}%")
    put(1, btc); o[2] = (None, "n/a (no free data feed)"); put(3, stable); put(4, real); put(5, yields); put(6, hy)
    o[7] = (None, "n/a (no free data feed; #9 is the closest stand-in)"); put(8, dollar); put(9, two); put(10, mvrv)
    if "netliq" in S: put(11, liq)
    else: o[11] = (None, "n/a (needs a free FRED API key)")
    put(12, ff); put(13, rcap)
    return o


def build_series():
    S = {}; notes = []
    def grab(key, fn):
        try: S[key] = fn()
        except Exception as e: notes.append(f"{key}: {e}")
    grab("DFII10", lambda: treasury("real", "10 YR"))
    grab("DGS2", lambda: treasury("nominal", "2 Yr"))
    grab("DGS10", lambda: treasury("nominal", "10 Yr"))
    grab("DGS30", lambda: treasury("nominal", "30 Yr"))
    grab("DFF", effr)
    cm = {}
    try: cm = coinmetrics()
    except Exception as e: notes.append(f"coinmetrics: {e}")
    if "PriceUSD" in cm: S["btc"] = cm["PriceUSD"]
    else:
        d = pd.read_csv(DATA / "BTC.csv"); S["btc"] = pd.Series(d.close.values, index=pd.to_datetime(d.date))
    if "CapMVRVCur" in cm: S["mvrv"] = cm["CapMVRVCur"]
    if "CapMrktCurUSD" in cm and "CapMVRVCur" in cm: S["rcap"] = (cm["CapMrktCurUSD"] / cm["CapMVRVCur"]).dropna()   # realized cap = market cap / MVRV
    grab("stable", stables)
    try: S["dxy"], src = dxy(); S["dxy_proxy"] = False
    except Exception as e: notes.append(f"dxy: {e}")
    try:
        h, i = yahoo("HYG", adj=True), yahoo("IEF", adj=True); S["hyratio"] = (h / i).dropna()
    except Exception as e: notes.append(f"hyratio: {e}")
    key = os.environ.get("FRED_API_KEY", "").strip()
    if key:
        grab("hyspread", lambda: fred_api("BAMLH0A0HYM2", key))
        try:
            w, g, r = fred_api("WALCL", key), fred_api("WTREGEN", key), fred_api("RRPONTSYD", key)
            idx = pd.date_range(w.index.min(), w.index.max(), freq="D")
            S["netliq"] = (w.reindex(idx).ffill() - g.reindex(idx).ffill() - (r * 1000).reindex(idx).ffill().fillna(0)).dropna()   # millions USD
        except Exception as e: notes.append(f"netliq: {e}")
        notes.append("FRED API key in use: true high-yield spread and net liquidity enabled" if ("hyspread" in S or "netliq" in S) else "FRED key present but data fetch failed")
    else:
        notes.append("No FRED_API_KEY set: credit spreads use a dividend-adjusted HYG/IEF proxy and net liquidity (#11) is unavailable")
    return S, notes


def tally(states):
    av = [v[0] for v in states.values() if v[0] is not None]
    b, r = sum(1 for x in av if x == 1), sum(1 for x in av if x == -1)
    net = (b - r) / len(av) if av else 0
    band = "Favorable" if net >= FAVORABLE_NET else ("Unfavorable" if net <= UNFAVORABLE_NET else "Mixed")
    return {"bullish": b, "bearish": r, "neutral": len(av) - b - r, "available": len(av), "net": round(net, 2), "band": band}


def live():
    S, notes = build_series()
    t = pd.Timestamp.utcnow().tz_localize(None).normalize()
    st = check_states(t, S)
    tl = tally(st)
    prev = json.loads((DATA / "regime.json").read_text()) if (DATA / "regime.json").exists() else {}
    hist = prev.get("history", [])
    out = {"date": str(t.date()), "updated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **tl,
           "prev_band": prev.get("band"), "band_changed": prev.get("band") not in (None, tl["band"]),
           "checks": [{"n": n, "name": NAMES[n], "state": {1: "bullish", -1: "bearish", 0: "neutral", None: "n/a"}[v[0]], "value": v[1]}
                      for n, v in st.items()],
           "notes": notes, "thresholds_note": "Bullish/bearish levels are the report's judgment calls; see regime_backtest.json for what history says.",
           "history": (hist + [{"date": str(t.date()), "band": tl["band"], "net": tl["net"], "bullish": tl["bullish"], "bearish": tl["bearish"],
                                "available": tl["available"]}])[-104:]}
    bt = DATA / "regime_backtest.json"
    if bt.exists(): out["backtest_summary"] = json.loads(bt.read_text()).get("summary")
    (DATA / "regime.json").write_text(json.dumps(out, indent=1))
    print(json.dumps({k: out[k] for k in ("date", "band", "net", "bullish", "bearish", "neutral", "available")}))
    for c in out["checks"]: print(c["n"], c["name"], "|", c["state"], "|", c["value"])
    print("notes:", notes)


def backtest():
    S, notes = build_series()
    print("notes:", notes)
    # equal-weight watchlist stock index (survivorship-biased: today's watchlist)
    wl = json.loads(Path("watchlist.json").read_text()); rets = []
    for s in wl["stocks"]:
        p = DATA / f"{s}.csv"
        if not p.exists(): continue
        d = pd.read_csv(p); d = d[d.volume > 0]
        if len(d) < 400: continue
        rets.append(pd.Series(d.close.values, index=pd.to_datetime(d.date)).pct_change())
    idx = (1 + pd.concat(rets, axis=1).mean(axis=1).fillna(0)).cumprod()
    weeks = pd.date_range("2014-01-05", pd.Timestamp.utcnow().tz_localize(None).normalize() - pd.Timedelta(days=30), freq="W-SUN")
    rows = []
    for t in weeks:
        st = check_states(t, S); tl = tally(st)
        fb = at(S["btc"], t + pd.Timedelta(days=28)) / at(S["btc"], t) - 1 if fresh(S["btc"], t + pd.Timedelta(days=28), 7) else np.nan
        i0 = idx[:t]; i1 = idx[:t + pd.Timedelta(days=28)]
        fs = float(i1.iloc[-1] / i0.iloc[-1] - 1) if len(i0) and len(i1) else np.nan
        r = {"date": t, "btc_fwd": 100 * fb, "stock_fwd": 100 * fs, "band": tl["band"], "net": tl["net"], "available": tl["available"]}
        for n, v in st.items(): r[f"c{n}"] = v[0]
        rows.append(r)
    R = pd.DataFrame(rows)
    def stat(x, col):
        x = x[col].dropna()
        if len(x) < 8: return None
        neff = max(len(x) / 4, 2)      # weekly samples overlap by 4 weeks
        return {"n": int(len(x)), "avg_4wk_pct": round(float(x.mean()), 2), "margin_pct": round(float(1.96 * x.std() / np.sqrt(neff)), 2)}
    out = {"weeks": len(R), "from": str(R.date.min().date()), "to": str(R.date.max().date()), "checks": {}, "bands": {}, "notes": notes,
           "caveat": "Overlapping 4-week windows; stock index is today's watchlist (survivorship-biased); BTC history includes the 2014-15 and 2018, 2022 bear markets and 2020-21 bull run."}
    allm = {"btc": stat(R, "btc_fwd"), "stocks": stat(R, "stock_fwd")}
    out["all_weeks"] = allm
    for n in NAMES:
        col = f"c{n}"
        if col not in R or R[col].notna().sum() < 20: out["checks"][n] = "no usable history"; continue
        out["checks"][n] = {lab: {"btc": stat(R[R[col] == v], "btc_fwd"), "stocks": stat(R[R[col] == v], "stock_fwd")}
                            for lab, v in (("bullish", 1), ("neutral", 0), ("bearish", -1))}
    for b in ("Favorable", "Mixed", "Unfavorable"):
        out["bands"][b] = {"btc": stat(R[R.band == b], "btc_fwd"), "stocks": stat(R[R.band == b], "stock_fwd")}
    out["summary"] = {"bands": out["bands"], "all_weeks": allm, "from": out["from"], "to": out["to"]}
    (DATA / "regime_backtest.json").write_text(json.dumps(out, indent=1, default=str))
    print("ALL", allm)
    for b, v in out["bands"].items(): print("BAND", b, v)
    for n, v in out["checks"].items():
        print("CHECK", n, NAMES[n]); 
        if isinstance(v, dict):
            for lab, d in v.items(): print("    ", lab, d)
        else: print("    ", v)


if __name__ == "__main__":
    backtest() if len(sys.argv) > 1 and sys.argv[1] == "backtest" else live()
