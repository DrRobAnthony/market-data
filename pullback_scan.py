"""Rob's 55-day-low entry (paper mode). The only entry rule the bot emails.

BUY  (next open) when, on a completed daily bar:
     1. a new 55-day low was set within the last 5 trading days
     2. 14-day RSI is under 30 and higher than the day before (turning up)
     3. volume reached 1.5x its 20-day average on at least one of the last 5 days
SELL at the stop, 10% below the entry price; otherwise at the next open after the first close
     above the 5-day average, or after 10 trading days.
LIMITS: at most 5 trades open at once, each at most 10% of the account. If more signals than slots
     appear, the lowest RSI goes first (a tie-break, not a tested edge).
WAIT: no buy when an earnings report is due within 10 trading days (stocks) or a cliff token unlock
     within 5 days (crypto). The name goes on hold and is bought after the event passes if the rule
     is still true then.
Every trade is also scored with a 2% stop and with no stop, on identical entries, for comparison.
If a stock opens below the stop, the fill is that open, so a loss can exceed the stop.
All watchlist stocks are recorded; only stocks passing the growth screen are taken.
Crypto is watch-only: recorded and shown, never counted as a trade, because this rule has lost money
on crypto so far (under 2 years of data). Results are after 0.2% costs.
"""
import csv
import json
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
import event_dates as E
import fetch_data as F

RSI_MAX, LOW_N, WITHIN, VOL_X = 30, 55, 5, 1.5
MAX_HOLD, COST, MAX_POSITION_PCT = 10, 0.002, 10.0
MAX_OPEN, EARNINGS_DAYS, UNLOCK_DAYS = 5, 10, 5
LIVE = "stop_10pct"
STOPS = {"stop_2pct": 0.02, "stop_10pct": 0.10, "no_stop": None}
STATE = F.DATA / "pullback_paper.json"
OUT = F.DATA / "pullback_signals.json"
HISTORY = ("All watchlist stocks with the 10% stop, after 0.2% costs: 2012-21 60% wins, -0.16% per trade; 2022 to "
           "20 Aug 2026 68% wins, +0.88%; 21 Aug to Dec 2026 67% wins, +0.13%. The earnings wait and the five-trade "
           "limit are not in those numbers. Today's watchlist was chosen with hindsight, so expect less. "
           "Paper mode until the live record proves it.")
CRYPTO_HISTORY = ("Tested on under 2 years of crypto prices without the volume rule or a stop, after 0.4% costs: 44% wins "
                  "and -2.64% per trade up to 20 Aug 2026, 62% wins and -0.62% since. Losing on average, so watch-only.")


def load(sym):
    p = F.DATA / f"{sym}.csv"
    if not p.exists():
        return []
    with p.open() as f:
        rows = [(r["date"], float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"]),
                 float(r["volume"] or 0)) for r in csv.DictReader(f)]
    return F.completed_bars(rows)


def rsi14(c):
    out, u, d = [50.0], 0.0, 0.0
    for a, b in zip(c, c[1:]):
        u += (max(b - a, 0) - u) / 14
        d += (max(a - b, 0) - d) / 14
        out.append(100 - 100 / (1 + u / d) if d > 0 else 100.0)
    return out


def rel_volume(b, i):
    """Highest volume of the last 5 days divided by the average of the 20 days before today."""
    avg = sum(x[5] for x in b[i - 20:i]) / 20
    return max(x[5] for x in b[i - WITHIN + 1:i + 1]) / avg if avg else 0.0


def is_entry(b, r, i):
    if i < 260 or not (r[i] < RSI_MAX and r[i] > r[i - 1]):
        return False
    new_low = any(b[k][3] < min(x[3] for x in b[k - LOW_N:k]) for k in range(i - WITHIN + 1, i + 1))
    return new_low and rel_volume(b, i) >= VOL_X


def exit_of(b, k, stop):
    """Signal on bar k, bought at the open of k+1. -> (bar, price, reason).
    price is None when the sale is due at an open that has not happened yet; None if still held."""
    if k + 1 >= len(b):
        return None
    floor = b[k + 1][1] * (1 - stop) if stop else 0.0
    for j in range(k + 1, len(b)):
        if b[j][3] <= floor:
            return j, min(floor, b[j][1]), "stop"
        bounced = b[j][4] > sum(x[4] for x in b[j - 4:j + 1]) / 5
        if bounced or j - k >= MAX_HOLD:
            why = "bounce" if bounced else "time"
            return (j + 1, b[j + 1][1], why) if j + 1 < len(b) else (j, None, why)
    return None


def blackout(group, symbol, day):
    """(event date to wait out or None, True if the dates are known)."""
    d0 = date.fromisoformat(day)
    if group == "stock":
        dates = E.earnings(symbol)
        if dates is None:
            return None, False
        # a report dated on the signal day is already out when the scan runs that night
        for x in dates:
            e = date.fromisoformat(x)
            if e > d0 and sum((d0 + timedelta(n)).weekday() < 5 for n in range(1, (e - d0).days + 1)) <= EARNINGS_DAYS:
                return x, True
        return None, any(x > day for x in dates)
    dates = E.unlocks(symbol)
    if dates is None:
        return None, False
    buy_day = d0 + timedelta(1)
    for x in dates:
        if 0 <= (date.fromisoformat(x) - buy_day).days <= UNLOCK_DAYS:
            return x, True
    return None, True


def main():
    wl = json.loads(Path("watchlist.json").read_text())
    fund = F.load_fundamentals()
    st = json.loads(STATE.read_text()) if STATE.exists() else {"processed": {}, "trades": [], "holds": {}}
    trades, holds = st["trades"], st["holds"]
    bars, idx, group_of, newest, todo = {}, {}, {}, {}, []
    for g, key in (("stock", "stocks"), ("crypto", "cryptos")):
        mine = {s: b for s in dict.fromkeys(wl[key]) if len(b := load(s)) > 261}
        if not mine:
            continue
        newest[g] = Counter(b[-1][0] for b in mine.values()).most_common(1)[0][0]
        seen = st["processed"].get(g)
        days = {x[0] for b in mine.values() for x in b[-60:]}
        todo += [(d, 0 if g == "stock" else 1, g) for d in days
                 if d <= newest[g] and (d == newest[g] if seen is None else d > seen)]
        for s, b in mine.items():
            bars[s], group_of[s] = b, g
            idx[s] = {x[0]: i for i, x in enumerate(b)}
    rsi = {s: rsi14([x[4] for x in b]) for s, b in bars.items()}

    def live_exit(t, day):
        """Exit of the live rule using bars up to `day`; None while the trade is still on."""
        s = t["symbol"]
        if s not in bars or t["signal_date"] not in idx[s]:
            return None
        upto = [x for x in bars[s] if x[0] <= day]
        return exit_of(upto, idx[s][t["signal_date"]], STOPS[LIVE])

    for day, _, g in sorted(todo):          # one day at a time; catches up after missed runs
        found = []
        for s, b in bars.items():
            i = idx[s].get(day)
            if group_of[s] != g or i is None:
                continue
            on = is_entry(b, rsi[s], i)
            if s in holds and holds[s]["event"] <= day and not on:
                del holds[s]                # event over and the setup is gone
            if not on:
                continue
            prev = next((t for t in reversed(trades) if t["symbol"] == s), None)
            if prev:
                x = live_exit(prev, day)
                if x is None or x[1] is None:
                    continue                # previous trade is still on
            event, known = blackout(g, s, day)
            status = F.fundamentals_status(s, g, fund)
            ok = status in F.ELIGIBLE_FUNDAMENTALS
            if event:
                holds[s] = {"group": g, "event": event, "why": "earnings report" if g == "stock" else "token unlock",
                            "since": holds.get(s, {}).get("since", day), "eligible": ok}
                continue
            found.append({"symbol": s, "group": g, "signal_date": day, "close": b[i][4], "rsi": round(rsi[s][i], 1),
                          "rel_volume": round(rel_volume(b, i), 2), "fundamentals": status, "eligible": ok,
                          "event_date_known": known, "resumed_after": holds.pop(s, {}).get("event"),
                          "taken": False, "why_not": None, "results": {}})
        slots = MAX_OPEN - sum(1 for t in trades if t["taken"] and live_exit(t, day) is None)
        for t in sorted(found, key=lambda t: t["rsi"]):       # most oversold first
            if g == "crypto":
                t["why_not"] = "crypto is watch-only"
            elif not t["eligible"]:
                t["why_not"] = "growth screen"
            elif day != newest[g]:
                t["why_not"] = "scan ran late"
            elif slots <= 0:
                t["why_not"] = f"already {MAX_OPEN} open trades"
            else:
                t["taken"], slots = True, slots - 1
            trades.append(t)
        st["processed"][g] = day

    # score each trade under all three stops
    for t in trades:
        s = t["symbol"]
        if len(t["results"]) == len(STOPS) or s not in bars or t["signal_date"] not in idx[s]:
            continue
        b, k = bars[s], idx[s][t["signal_date"]]
        for name, stop in STOPS.items():
            x = None if name in t["results"] else exit_of(b, k, stop)
            if x and x[1] is not None:
                t["results"][name] = {"exit_date": b[x[0]][0], "reason": x[2],
                                      "ret_pct": round(100 * (x[1] / b[k + 1][1] - 1 - COST), 2)}

    # Alerts are rebuilt from the saved record, so a second run the same night repeats them, never loses them.
    show = ("symbol", "signal_date", "close", "rsi", "rel_volume", "event_date_known", "resumed_after")
    fresh = [t for t in trades if t["signal_date"] == newest.get(t["group"])]
    buys = [{k: t[k] for k in show} for t in fresh if t["taken"]]
    crypto = [{k: t[k] for k in show} for t in fresh if t["group"] == "crypto"]
    sells, open_now = [], []
    for t in trades:
        s = t["symbol"]
        if not t["taken"] or s not in bars or t["signal_date"] not in idx[s]:
            continue
        b, k, last = bars[s], idx[s][t["signal_date"]], newest[t["group"]]
        x = live_exit(t, last)
        if x is None:
            e = b[k + 1][1] if k + 1 < len(b) else None
            open_now.append({"symbol": s, "signal_date": t["signal_date"], "entry": e, "close": b[-1][4],
                             "stop": round(e * (1 - STOPS[LIVE]), 2) if e else None,
                             "ret_pct": round(100 * (b[-1][4] / e - 1), 2) if e else None})
        elif b[x[0]][0] == last and (x[1] is None or x[2] == "stop"):
            sells.append({"symbol": s, "date": last, "signal_date": t["signal_date"], "reason": x[2],
                          "action": "hit its stop" if x[2] == "stop" else "sell at the next open"})

    def score(ts):
        out = {"n": len(ts)}
        for name in STOPS if ts else ():
            v = [t["results"][name]["ret_pct"] for t in ts]
            out[name] = {"win_pct": round(100 * sum(x > 0 for x in v) / len(v), 1),
                         "avg_ret_pct": round(sum(v) / len(v), 2), "worst_pct": min(v)}
        return out
    done = [t for t in trades if len(t["results"]) == len(STOPS)]     # same trades for all three stops
    board = {"all_stocks": score([t for t in done if t["group"] == "stock"]),
             "taken": score([t for t in done if t["taken"]]),
             "crypto_watch_only": score([t for t in done if t["group"] == "crypto"])}
    STATE.write_text(json.dumps(st, indent=1))
    OUT.write_text(json.dumps({
        "date": newest.get("stock"), "crypto_date": newest.get("crypto"), "paper_mode": True,
        "max_position_pct": MAX_POSITION_PCT, "max_open": MAX_OPEN, "stop_pct": 100 * STOPS[LIVE],
        "buys": buys, "sells": sells, "open_trades": open_now, "crypto_watch_only": crypto,
        "on_hold": [dict(symbol=s, **h) for s, h in sorted(holds.items()) if h["eligible"] or h["group"] == "crypto"],
        "no_slot": [t["symbol"] for t in fresh if (t["why_not"] or "").startswith("already")],
        "failed_growth_screen": [t["symbol"] for t in fresh if t["why_not"] == "growth screen"],
        "history": HISTORY, "crypto_history": CRYPTO_HISTORY, "scoreboard": board}, indent=1))
    print(f"{newest}: {len(buys)} buys, {len(sells)} sells, {len(open_now)} open, {len(holds)} on hold, {board}")


if __name__ == "__main__":
    main()
