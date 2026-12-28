"""50/200-day cross alerts for EVERY watchlist stock and crypto (information only; not shown to predict).
golden = 50-day average crosses above the 200-day; death = 50-day crosses below the 200-day.
Looks at the last 3 bars so a missed night is caught; the email step dedupes. Writes data/cross_signals.json.
"""
import csv, json
from pathlib import Path
from collections import Counter

DATA = Path("data")

HISTORY = {
    "death": {"stock": "After a death cross, watchlist stocks went on to gain MORE than an ordinary day over the next 60 days "
                       "(+6.2% in 2011-21 and +5.4% in 2022-26 versus about +4.3-4.4% for any day; difference +1.9% and +1.0%, "
                       "margin of error about 2%). So it has not worked as a sell signal for stocks.",
              "crypto": "Crypto after a death cross did worse than average (about -16% over 60 days versus +1% for any day), "
                        "but that is only 37 cases from about 2 years of mostly bear-market data, margin of error about 22%."},
    "golden": {"stock": "After a golden cross, watchlist stocks gained slightly LESS than an ordinary day over the next 60 days "
                        "(+3.5% in 2011-21 and +4.3% in 2022-26 versus +4.3-4.4% for any day; difference -0.8% and -0.1%, "
                        "margin of error about 2%). So it has not worked as a buy signal for stocks.",
               "crypto": "Crypto after a golden cross did worse than average (about -13% over 60 days versus +1% for any day), "
                         "from only 53 cases in about 2 years of mostly bear-market data, margin of error about 28%."}}


def load(sym):
    p = DATA / f"{sym}.csv"
    if not p.exists(): return None
    out = []
    with p.open() as f:
        for r in csv.DictReader(f):
            try: out.append((r["date"], float(r["close"])))
            except (ValueError, KeyError): pass
    return out if len(out) > 260 else None


def sma_at(c, i, n):
    return sum(c[i - n + 1:i + 1]) / n


def main():
    wl = json.loads(Path("watchlist.json").read_text())
    groups = {"stock": wl.get("stocks", []), "crypto": wl.get("cryptos", [])}
    hf = DATA / "holdings.json"
    held = set(json.loads(hf.read_text()).get("holdings", [])) if hf.exists() else set()
    px = {s: (g, r) for g, ss in groups.items() for s in ss if (r := load(s))}
    lastg = {g: Counter(r[-1][0] for gg, r in px.values() if gg == g).most_common(1)[0][0] for g in groups}
    events = []
    for s, (g, r) in px.items():
        r = [x for x in r if x[0] <= lastg[g]]
        if not r or r[-1][0] != lastg[g] or len(r) < 205: continue
        c = [x[1] for x in r]
        for back in range(3):
            i = len(c) - 1 - back
            a, b = sma_at(c, i, 50), sma_at(c, i, 200); a0, b0 = sma_at(c, i - 1, 50), sma_at(c, i - 1, 200)
            typ = "golden" if (a > b and a0 <= b0) else ("death" if (a < b and a0 >= b0) else None)
            if typ:
                events.append({"symbol": s, "group": g, "type": typ, "date": r[i][0], "close": c[i],
                               "gap_pct": round(100 * (a - b) / b, 2), "held": s in held, "history": HISTORY[typ][g]})
                break
    events.sort(key=lambda e: (not e["held"], e["date"]), reverse=False)
    (DATA / "cross_signals.json").write_text(json.dumps({"date": max(lastg.values()), "events": events,
        "note": "information only; history shows no reliable follow-through in either direction for stocks"}, indent=1))
    print(len(events), "cross events:", [(e["symbol"], e["type"], e["date"]) for e in events][:20])


if __name__ == "__main__":
    main()
