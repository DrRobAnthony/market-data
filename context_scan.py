"""Market context for the daily email: breadth, VIX, crypto Fear & Greed, and 50/200 "approaching" alerts.

Context only; none of it is a buy or sell signal. "Approaching" = a stock or coin you hold
(data/holdings.json) whose 50-day average is still above its 200-day but within 1% and closing in.
Completed crosses come from cross_scan.py. Writes data/context.json.
"""
import json
import urllib.request
from collections import Counter
from pathlib import Path
import fetch_data as F
from pullback_scan import load

OUT = F.DATA / "context.json"


def avg(c, n, back=0):
    end = len(c) - back
    return sum(c[end - n:end]) / n


def fear_greed():
    try:
        req = urllib.request.Request("https://api.alternative.me/fng/?limit=2", headers={"User-Agent": "Mozilla/5.0"})
        d = json.load(urllib.request.urlopen(req, timeout=30))["data"]
        return {"value": int(d[0]["value"]), "label": d[0]["value_classification"], "prev": int(d[1]["value"])}
    except Exception as e:
        return {"error": str(e)[:120]}


def main():
    wl = json.loads(Path("watchlist.json").read_text())
    hf = F.DATA / "holdings.json"
    held = set(json.loads(hf.read_text()).get("holdings", [])) if hf.exists() else set()
    n = up200 = up50 = 0
    day, approaching = {}, []
    for g, key in (("stock", "stocks"), ("crypto", "cryptos")):
        px = {s: b for s in dict.fromkeys(wl[key]) if len(b := load(s)) > 261}
        if not px:
            continue
        day[g] = Counter(b[-1][0] for b in px.values()).most_common(1)[0][0]
        for s, b in px.items():
            c = [x[4] for x in b if x[0] <= day[g]]
            if g == "stock":
                n += 1
                up200 += c[-1] > avg(c, 200)
                up50 += c[-1] > avg(c, 50)
            gap = avg(c, 50) / avg(c, 200) - 1
            if s in held and 0 < gap < 0.01 and gap < avg(c, 50, 5) / avg(c, 200, 5) - 1:
                approaching.append({"symbol": s, "group": g, "gap_pct": round(100 * gap, 2), "close": c[-1]})
    vf = F.DATA / "vix.json"
    vix = json.loads(vf.read_text()) if vf.exists() else {}
    OUT.write_text(json.dumps({
        "date": day.get("stock"), "crypto_date": day.get("crypto"),
        "breadth_above_200d_pct": round(100 * up200 / n, 1) if n else None,
        "breadth_above_50d_pct": round(100 * up50 / n, 1) if n else None,
        "vix": vix.get("close"), "crypto_fear_greed": fear_greed(), "approaching": approaching}, indent=1))
    print(OUT.read_text())


if __name__ == "__main__":
    main()
