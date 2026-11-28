"""VIX alert (market-wide fear gauge for the S&P 500; there is no per-stock VIX).

Writes data/vix.json every night. 'ping' is true on every night the VIX closes at 30 or higher,
which keeps pinging daily while it stays in the 30-40 band (and says so if it goes above 40).
Source: Yahoo (^VIX) first, Stooq as a backup.
"""
import csv, io, json, time, urllib.request
from pathlib import Path

OUT = Path("data/vix.json")
LOW, HIGH = 30.0, 40.0


def yahoo():
    import yfinance as yf
    h = yf.Ticker("^VIX").history(period="3mo")
    return [(d.strftime("%Y-%m-%d"), float(c)) for d, c in zip(h.index, h["Close"]) if c == c]


def stooq():
    req = urllib.request.Request("https://stooq.com/q/d/l/?s=^vix&i=d", headers={"User-Agent": "Mozilla/5.0"})
    txt = urllib.request.urlopen(req, timeout=30).read().decode()
    return [(r["Date"], float(r["Close"])) for r in csv.DictReader(io.StringIO(txt)) if r.get("Close")]


def zone(v):
    return "above_40" if v > HIGH else ("30_to_40" if v >= LOW else "below_30")


def main():
    rows, err = None, []
    for name, fn in (("yahoo", yahoo), ("stooq", stooq)):
        try:
            rows = fn()
            if rows:
                src = name
                break
        except Exception as e:
            err.append(f"{name}: {e}")
    if not rows:
        OUT.write_text(json.dumps({"ok": False, "errors": err, "updated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}, indent=1))
        print("VIX fetch failed:", err); return
    rows = sorted(rows)[-30:]
    d, v = rows[-1]
    z = zone(v)
    run = 0
    for _, x in reversed(rows):
        if zone(x) == z: run += 1
        else: break
    OUT.write_text(json.dumps({"ok": True, "source": src, "date": d, "close": round(v, 2), "zone": z,
                               "days_in_zone": run, "ping": v >= LOW,
                               "prev_close": round(rows[-2][1], 2) if len(rows) > 1 else None,
                               "updated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}, indent=1))
    print(f"VIX {v:.2f} on {d} ({z}, {run} day(s) in zone), ping={v >= LOW}")


if __name__ == "__main__":
    main()
