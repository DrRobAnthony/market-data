"""Pre-market volume snapshot (LIVE ONLY: Yahoo keeps intraday history for days, so this cannot be back-tested).

Run before the US open. For each watchlist stock: the pre-market price change vs yesterday's close and
yesterday's relative volume (volume / 20-day average).
FINDING (2026-11-28 test): Yahoo's free feed returns pre-market prices but ZERO volume on pre-market bars, so true
pre-market volume is not available from free data. The flag therefore uses the pre-market price GAP, and shows
the prior day's relative volume next to it. Real pre-market volume needs a paid feed (e.g. Polygon, Databento).
"""
import json, subprocess, sys, time
from pathlib import Path

DATA = Path("data")
MOVE_PCT = 2.0        # flag stocks trading at least 2% away from yesterday's close before the open (first guess)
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
            move = 100 * (last / prev_close - 1)
            yv = float(daily["Volume"].iloc[-2] if daily.index[-1].date() == day else daily["Volume"].iloc[-1])
            out.append({"symbol": s, "price": round(last, 2), "move_pct": round(move, 2),
                        "prev_day_rvol": round(yv / avgv, 1) if avgv else None,
                        "premarket_volume_reported": int(pv),
                        "flag": abs(move) >= MOVE_PCT})
        except Exception:
            errors += 1
        time.sleep(0.3)
    out.sort(key=lambda x: -abs(x["move_pct"]))
    Path(DATA / "premarket.json").write_text(json.dumps({
        "ok": bool(out), "updated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "checked": len(syms), "errors": errors, "flag_rule": f"pre-market price at least {MOVE_PCT}% away from yesterday's close (volume not available from the free feed)",
        "volume_available": any(x["premarket_volume_reported"] > 0 for x in out),
        "flagged": [x for x in out if x["flag"]][:15], "top_movers": out[:10]}, indent=1))
    print(f"premarket: {len(out)} stocks with data, {sum(x['flag'] for x in out)} flagged, {errors} errors")


if __name__ == "__main__":
    main()
