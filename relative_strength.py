"""QQQ vs SPY relative strength alert (information only).

Compares the 20-trading-day return of QQQ (Nasdaq-100, tech and growth) with SPY (S&P 500).
QQQ leads when its 20-day return beats SPY's by at least BUFFER points; SPY leads when it beats QQQ
by at least BUFFER points. In between, the last leader is kept so the alert does not flip back and
forth on noise. Stateless: the leader is replayed from the saved prices every run, so re-runs are
harmless. 'changed_date' is the day the leader last switched; the email dedupes on it.
Reads data/QQQ.csv and data/SPY.csv, writes data/relative_strength.json.
"""
import csv, json, time
from pathlib import Path

DATA = Path("data")
WINDOW, BUFFER, REPLAY = 20, 0.75, 400


def load(sym):
    with (DATA / f"{sym}.csv").open() as f:
        return {r["date"]: float(r["close"]) for r in csv.DictReader(f) if r.get("close")}


def main():
    out = DATA / "relative_strength.json"
    try:
        q, s = load("QQQ"), load("SPY")
        dates = sorted(set(q) & set(s))
        if len(dates) < WINDOW + 2:
            raise ValueError("not enough overlapping price history")
        dates = dates[-(REPLAY + WINDOW):]
        leader, changed, flips = None, None, 0
        diffs = {}
        for i in range(WINDOW, len(dates)):
            d0, d1 = dates[i - WINDOW], dates[i]
            diff = 100 * ((q[d1] / q[d0]) - (s[d1] / s[d0]))
            diffs[d1] = diff
            new = "QQQ" if diff >= BUFFER else ("SPY" if diff <= -BUFFER else leader)
            if new != leader:
                if leader is not None: flips += 1
                changed = d1
                leader = new
        last = dates[-1]
        d0 = dates[-1 - WINDOW]
        rq, rs = 100 * (q[last] / q[d0] - 1), 100 * (s[last] / s[d0] - 1)
        note = ("QQQ is ahead: tech and growth are leading." if leader == "QQQ"
                else "SPY is ahead: money may be moving toward defensive or value stocks.")
        res = {"ok": True, "date": last, "window_days": WINDOW, "buffer_pts": BUFFER, "leader": leader,
               "changed_date": changed, "qqq_return_pct": round(rq, 2), "spy_return_pct": round(rs, 2),
               "gap_pts": round(rq - rs, 2), "flips_in_replay": flips, "note": note,
               "caveat": "Information only. A 20-day lead has not been tested as a trading signal.",
               "updated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        out.write_text(json.dumps(res, indent=1))
        print(f"{last}: {leader} leads (QQQ {rq:+.2f}% vs SPY {rs:+.2f}% over {WINDOW} days), since {changed}, {flips} flips in replay")
    except Exception as e:
        out.write_text(json.dumps({"ok": False, "error": str(e),
                                   "updated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}, indent=1))
        print("relative strength failed:", e)


if __name__ == "__main__":
    main()
