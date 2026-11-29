"""Pre-market volume snapshot (LIVE ONLY: Yahoo keeps intraday history for days, so this cannot be back-tested).

Run before the US open. For each watchlist stock: pre-market volume so far (4:00-9:30 ET), as a percent of its
20-day average DAILY volume, and the pre-market price change vs yesterday's close.
A stock is flagged when pre-market volume is at least FLAG_PCT of a normal full day and price is moving.
FLAG_PCT is a first guess, not a tested number; the log lets us tune it from what actually happens.
"""
import json, subprocess, sys, time
from pathlib import Path

DATA = Path("data")
FLAG_PCT = 10.0       # pre-market volume >= 10% of a normal full day's volume
MOVE_PCT = 1.0        # and price at least 1% away from yesterday's close
try:
    import yfinance as yf
except ImportError:
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "yfinance"], check=True)
    import yfinance as yf


def main():
    wl = json.loads(Path("watchlist.json").read_text())
    syms = [s for s in wl.get("stocks", []) if "." not in s]      # US listings only
    out, errors = [], 0
    for s in syms:
        try:
            t = yf.Ticker(s)
            intr = t.history(period="1d", interval="5m", prepost=True)
            daily = t.history(period="2mo", interval="1d")
            if intr.empty or len(daily) < 21:
                continue
            day = intr.index[-1].date()
            pre = intr[(intr.index.date == day) & ((intr.index.hour < 9) | ((intr.index.hour == 9) & (intr.index.minute < 30)))]
            if pre.empty:
                continue
            avgv = float(daily["Volume"].iloc[-21:-1].mean())
            prev_close = float(daily["Close"].iloc[-2] if daily.index[-1].date() == day else daily["Close"].iloc[-1])
            pv = float(pre["Volume"].sum()); last = float(pre["Close"].iloc[-1])
            pct_vol = 100 * pv / avgv if avgv else 0
            move = 100 * (last / prev_close - 1)
            out.append({"symbol": s, "premarket_volume": int(pv), "pct_of_avg_day": round(pct_vol, 1),
                        "price": round(last, 2), "move_pct": round(move, 2),
                        "flag": pct_vol >= FLAG_PCT and abs(move) >= MOVE_PCT})
        except Exception:
            errors += 1
        time.sleep(0.3)
    out.sort(key=lambda x: -x["pct_of_avg_day"])
    Path(DATA / "premarket.json").write_text(json.dumps({
        "ok": bool(out), "updated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "checked": len(syms), "errors": errors, "flag_rule": f"pre-market volume >= {FLAG_PCT}% of 20-day average daily volume and price move >= {MOVE_PCT}%",
        "flagged": [x for x in out if x["flag"]][:15], "top_by_volume": out[:10]}, indent=1))
    print(f"premarket: {len(out)} stocks with data, {sum(x['flag'] for x in out)} flagged, {errors} errors")


if __name__ == "__main__":
    main()
