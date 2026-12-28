"""Nightly market-data fetcher + signal scanner (v3).

Runs inside GitHub Actions. Steps:
  1. Download full daily OHLCV history for every symbol in watchlist.json
     (stocks: Yahoo/yfinance primary, Stooq backup; crypto: CryptoCompare
     primary, Kraken backup) -> data/<SYMBOL>.csv
  2. Run the validated trend-breakout scanner on each symbol's latest bar
     -> data/signals.json (entry / stop-loss / take-profit / thesis /
     Monte Carlo 30-day price range)

Strategy: daily-bar Donchian breakout with EMA50/200 trend filter,
ATR(14)-based levels (multipliers in PARAMS below). Signals use completed
daily bars only. Every signal is appended to data/signal_log.json and scored
by ledger.py (average R, live vs backtest).
"""
import csv
import os
import io
import json
import random
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import indicators  # shared per-bar maths (status log, ledger benchmark)

try:
    import yfinance as yf
except ImportError:
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "yfinance"],
                   check=False)
    try:
        import yfinance as yf
    except ImportError:
        yf = None

UA = {"User-Agent": "Mozilla/5.0 (data pipeline; personal use)"}
DATA = Path("data")
DATA.mkdir(exist_ok=True)

KRAKEN_PAIRS = {"BTC": "XBTUSD", "ETH": "ETHUSD", "SOL": "SOLUSD",
                "XRP": "XRPUSD", "ADA": "ADAUSD", "DOGE": "DOGEUSD",
                "LINK": "LINKUSD"}

# SL/TP history: 3.0x/6.0x ATR at creation (2026-08-23; the "46% win, PF 1.49"
# figure belongs to this setting) -> 3.0x/7.5x the same day -> 1.5x/3.75x on
# 2026-09-12 (smaller-account risk sizing). Replay of these exact rules over
# 176 symbols, 2022 onward, gross of costs, hindsight watchlist:
#   3.0/6.0  ~42% win, PF ~1.45     3.0/7.5  ~38% win, PF ~1.53
#   1.5/3.75 ~34% win, PF ~1.30
# Change both numbers HERE only. The ledger scores each signal with the levels
# stored when it was emitted, so changing these never rewrites old results.
PARAMS = {"ema_fast": 50, "ema_slow": 200, "atr_n": 14, "breakout_n": 55,
          "sl_atr": 1.5, "tp_atr": 3.75, "rsi_max_long": 80,
          "rsi_min_short": 999}

# ---- Rob's two stipulations (added 2026-11-27) ----
# 1) Only buy companies whose revenue AND net income rose every year.
#    fundamentals.py maintains data/fundamentals.json (status: pass / fail /
#    no_data / error); crypto is "not_applicable". A breakout is emailed only
#    if its status is in ELIGIBLE_FUNDAMENTALS. ETFs and crypto have no
#    revenue or profit, so they are NOT eligible by default. To also allow
#    them, add "no_data" (ETFs) and "not_applicable" (crypto) to the set.
ELIGIBLE_FUNDAMENTALS = {"pass"}
# 2) Size every position so a 50% drop does not force a sale: the most the
#    account may lose if ONE position halves, as % of the account. 5.0 is a
#    placeholder until Rob sets his own number: the position-size cap is
#    this value / 0.5, so 5.0 -> no position above 10% of the account.
MAX_LOSS_IF_HALVED_PCT = 5.0
FUND_FILE = DATA / "fundamentals.json"
# Breakout signals are still logged and scored, but no longer emailed: they
# trailed random entries live (see ledger.json). pullback_scan.py replaces
# them for stocks. Set True to email breakouts again.
BREAKOUT_LIVE = False


# ---------------- data fetching ----------------

def http_get(url, timeout=60, retries=3):
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:
            last = e
            # A 429 (rate-limited) or 403 (blocked) means hammering it again
            # in 3-6 seconds won't help — back off much longer instead.
            msg = str(e)
            if "429" in msg or "403" in msg:
                time.sleep(20 * (attempt + 1))
            else:
                time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"GET failed after {retries} tries: {url} ({last})")


def validate(rows, min_rows=100):
    if len(rows) < min_rows:
        raise ValueError(f"too few rows: {len(rows)}")
    for d, o, h, l, c, v in rows[-500:]:
        if not (h >= l and h >= c >= 0 and h >= o >= 0 and c > 0):
            raise ValueError(f"bad OHLC on {d}: o={o} h={h} l={l} c={c}")
    dates = [r[0] for r in rows]
    if dates != sorted(dates):
        raise ValueError("dates not ascending")
    return rows


def write_csv(symbol, rows):
    path = DATA / f"{symbol}.csv"
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["date", "open", "high", "low", "close", "volume"])
        w.writerows(rows)
    print(f"  wrote {path} ({len(rows)} rows, last: {rows[-1][0]})")


def stock_yfinance(symbol):
    if yf is None:
        raise RuntimeError("yfinance unavailable")
    hist = yf.Ticker(symbol).history(period="max", auto_adjust=True)
    rows = []
    for idx, rec in hist.iterrows():
        rows.append((idx.strftime("%Y-%m-%d"), round(float(rec["Open"]), 4),
                     round(float(rec["High"]), 4), round(float(rec["Low"]), 4),
                     round(float(rec["Close"]), 4), float(rec["Volume"])))
    return rows


def stock_stooq(symbol):
    url = f"https://stooq.com/q/d/l/?s={symbol.lower()}.us&i=d"
    raw = http_get(url).decode("utf-8", "replace")
    rows = []
    for rec in csv.DictReader(io.StringIO(raw)):
        try:
            rows.append((rec["Date"], float(rec["Open"]), float(rec["High"]),
                         float(rec["Low"]), float(rec["Close"]),
                         float(rec.get("Volume") or 0)))
        except (KeyError, ValueError, TypeError):
            continue
    return rows

def crypto_cryptocompare(symbol):
    api_key = os.environ.get("CRYPTOCOMPARE_API_KEY", "")
    url = ("https://min-api.cryptocompare.com/data/v2/histoday"
           f"?fsym={symbol}&tsym=USD&allData=true&api_key={api_key}")
    js = json.loads(http_get(url))
    if js.get("Response") != "Success":
        raise RuntimeError(f"cryptocompare error: {js.get('Message')}")
    rows = []
    for d in js["Data"]["Data"]:
        if d["close"] <= 0:
            continue
        date = time.strftime("%Y-%m-%d", time.gmtime(d["time"]))
        rows.append((date, d["open"], d["high"], d["low"], d["close"],
                     d["volumeto"]))
    return rows


def crypto_kraken(symbol):
    pair = KRAKEN_PAIRS.get(symbol, symbol + "USD")
    url = f"https://api.kraken.com/0/public/OHLC?pair={pair}&interval=1440"
    js = json.loads(http_get(url))
    if js.get("error"):
        raise RuntimeError(f"kraken error: {js['error']}")
    key = [k for k in js["result"] if k != "last"][0]
    rows = []
    for c in js["result"][key]:
        date = time.strftime("%Y-%m-%d", time.gmtime(int(c[0])))
        rows.append((date, float(c[1]), float(c[2]), float(c[3]),
                     float(c[4]), float(c[6])))
    return rows


COINGECKO_IDS = {"PEARL": "pearl-2"}   # Pearl Research (PRL), pearlresearch.ai


def crypto_coingecko(symbol):
    """Daily closes only (no intraday high/low), so open=high=low=close."""
    cid = COINGECKO_IDS[symbol]
    url = (f"https://api.coingecko.com/api/v3/coins/{cid}/market_chart"
           "?vs_currency=usd&days=365&interval=daily")
    js = json.loads(http_get(url))
    vols = {time.strftime("%Y-%m-%d", time.gmtime(t / 1000)): v
            for t, v in js.get("total_volumes", [])}
    byday = {}
    for t, p in js["prices"]:
        if p and p > 0:
            byday[time.strftime("%Y-%m-%d", time.gmtime(t / 1000))] = p
    return [(d, p, p, p, p, vols.get(d, 0.0)) for d, p in sorted(byday.items())]


def _sane_pearl(rows):
    # guard against the look-alike "PRL" (Perle) tokens: real Pearl is ~$0.5-6
    last = rows[-1][4]
    if not (0.5 <= last <= 6):
        raise RuntimeError(f"price {last} not in Pearl range - wrong asset?")
    return rows


def pearl_gate(symbol):
    js = json.loads(http_get("https://api.gateio.ws/api/v4/spot/candlesticks"
                             "?currency_pair=PRL_USDT&interval=1d&limit=300"))
    rows = [(time.strftime("%Y-%m-%d", time.gmtime(int(c[0]))), float(c[5]),
             float(c[3]), float(c[4]), float(c[2]), float(c[6])) for c in js]
    return _sane_pearl(sorted(rows))


def pearl_mexc(symbol):
    js = json.loads(http_get("https://api.mexc.com/api/v3/klines"
                             "?symbol=PRLUSDT&interval=1d&limit=500"))
    rows = [(time.strftime("%Y-%m-%d", time.gmtime(int(c[0]) // 1000)),
             float(c[1]), float(c[2]), float(c[3]), float(c[4]), float(c[5]))
            for c in js]
    return _sane_pearl(sorted(rows))


def pearl_coingecko(symbol):
    time.sleep(20)
    return _sane_pearl(crypto_coingecko(symbol))


CCXT_EXCHANGES = ["binance", "okx", "bybit", "kucoin", "gate", "mexc", "bitget",
                  "kraken", "coinbase"]
_ccxt = None


def crypto_ccxt(symbol):
    """Backup source: first exchange (via ccxt) that lists SYMBOL/USDT or /USD.
    If we already hold a CSV for the symbol, the new last close must be within
    40% of it (guards against same-ticker look-alike tokens)."""
    global _ccxt
    if _ccxt is None:
        try:
            import ccxt as _c
        except ImportError:
            subprocess.run([sys.executable, "-m", "pip", "install", "-q", "ccxt"],
                           check=True)
            import ccxt as _c
        _ccxt = _c
    prev = None
    p = DATA / f"{symbol}.csv"
    if p.exists():
        try:
            prev = float(p.read_text().strip().splitlines()[-1].split(",")[4])
        except Exception:
            prev = None
    tried = []
    for ex_id in CCXT_EXCHANGES:
        try:
            ex = getattr(_ccxt, ex_id)({"enableRateLimit": True, "timeout": 30000})
            ex.load_markets()
            for quote in ("USDT", "USD", "USDC"):
                pair = f"{symbol}/{quote}"
                m = ex.markets.get(pair)
                if not m or not m.get("spot", True):
                    continue
                raw = ex.fetch_ohlcv(pair, "1d", limit=1000)
                rows = [(time.strftime("%Y-%m-%d", time.gmtime(c[0] / 1000)),
                         float(c[1]), float(c[2]), float(c[3]), float(c[4]),
                         float(c[5]) * float(c[4])) for c in raw if c[4]]
                if len(rows) < 30:
                    tried.append(f"{ex_id}:{pair} {len(rows)} rows")
                    continue
                last = rows[-1][4]
                if prev and not (0.6 * prev <= last <= 1.4 * prev):
                    tried.append(f"{ex_id}:{pair} price {last} vs held {prev}")
                    continue
                print(f"  ccxt exchange: {ex_id} pair {pair} last close {last}")
                return rows
        except Exception as e:
            tried.append(f"{ex_id}: {str(e)[:60]}")
    raise RuntimeError("ccxt found nothing usable: " + "; ".join(tried)[:200])


def try_sources(symbol, sources, min_rows=100):
    errors = []
    for name, fn in sources:
        # Retry each source once after a longer cooldown before giving up on
        # it and moving to the next source — helps with transient rate
        # limiting without masking a genuinely broken/blocked source.
        for attempt in range(2):
            try:
                rows = validate(fn(symbol), min_rows)
                print(f"  source: {name}")
                write_csv(symbol, rows)
                return True, None
            except Exception as e:
                err = f"{name}: {e}"
                if attempt == 0:
                    time.sleep(8)
                else:
                    errors.append(err)
    reason = " | ".join(errors)
    print(f"  FAILED all sources: {reason}")
    return False, reason[:300]


# ---------------- signal scanner (pure python, validated) ----------------

def ema_last(vals, span):
    k = 2 / (span + 1)
    e = vals[0]
    for v in vals[1:]:
        e = v * k + e * (1 - k)
    return e


def scan_symbol(rows, p=PARAMS):
    """rows: [(date,o,h,l,c,v), ...] oldest first. Signal on last bar or None."""
    o = [r[1] for r in rows]; h = [r[2] for r in rows]
    l = [r[3] for r in rows]; c = [r[4] for r in rows]
    n = len(c)
    if n < p["ema_slow"] + p["breakout_n"] + 5:
        return None
    ef = ema_last(c, p["ema_fast"])
    es = ema_last(c, p["ema_slow"])
    trs = [h[0] - l[0]]
    for i in range(1, n):
        trs.append(max(h[i] - l[i], abs(h[i] - c[i - 1]),
                       abs(l[i] - c[i - 1])))
    a = trs[0]
    alpha = 1 / p["atr_n"]
    for t in trs[1:]:
        a = t * alpha + a * (1 - alpha)
    ups = [max(c[i] - c[i - 1], 0) for i in range(1, n)]
    dns = [max(c[i - 1] - c[i], 0) for i in range(1, n)]
    au, ad = ups[0], dns[0]
    al = 1 / 14
    for u, d in zip(ups[1:], dns[1:]):
        au = u * al + au * (1 - al)
        ad = d * al + ad * (1 - al)
    rsi = 100 - 100 / (1 + au / ad) if ad > 0 else 100.0
    don_hi = max(h[-p["breakout_n"] - 1:-1])
    don_lo = min(l[-p["breakout_n"] - 1:-1])
    px = c[-1]
    sig = None
    if px > es and ef > es and px > don_hi and rsi < p["rsi_max_long"]:
        sig = {"side": "long", "entry": px, "sl": px - p["sl_atr"] * a,
               "tp": px + p["tp_atr"] * a,
               "thesis": (f"Confirmed uptrend (price above 200-day trend line, "
                          f"50-day above 200-day) and today closed above the "
                          f"prior {p['breakout_n']}-day high — a momentum "
                          f"breakout in trend direction.")}
    elif px < es and ef < es and px < don_lo and rsi > p["rsi_min_short"]:
        sig = {"side": "short", "entry": px, "sl": px + p["sl_atr"] * a,
               "tp": px - p["tp_atr"] * a,
               "thesis": (f"Confirmed downtrend (price below 200-day trend "
                          f"line, 50-day below 200-day) and today closed below "
                          f"the prior {p['breakout_n']}-day low — a momentum "
                          f"breakdown in trend direction.")}
    if sig is None:
        return None
    # Monte Carlo 30-day range from last 500 daily returns
    rets = [c[i] / c[i - 1] - 1 for i in range(max(1, n - 500), n)
            if c[i - 1] > 0]
    rng = random.Random(rows[-1][0])  # seeded by date -> reproducible
    finals = []
    for _ in range(2000):
        v = px
        for _ in range(30):
            v *= (1 + rng.choice(rets))
        finals.append(v)
    finals.sort()
    sig.update({
        "date": rows[-1][0],
        "atr": round(a, 6), "rsi": round(rsi, 1),
        "risk_pct": round(abs(sig["entry"] - sig["sl"]) / sig["entry"] * 100, 2),
        "reward_pct": round(abs(sig["tp"] - sig["entry"]) / sig["entry"] * 100, 2),
        "mc30_p5": round(finals[int(0.05 * len(finals))], 4),
        "mc30_p50": round(finals[len(finals) // 2], 4),
        "mc30_p95": round(finals[int(0.95 * len(finals))], 4),
    })
    sig["entry"] = round(sig["entry"], 6)
    sig["sl"] = round(sig["sl"], 6)
    sig["tp"] = round(sig["tp"], 6)
    return sig


# ---------------- completed-bar rule + signal log ----------------

def completed_bars(rows, today_utc=None):
    """Drop a trailing bar dated today (UTC) or later: it is still forming.

    Crypto daily bars roll over at 00:00 UTC, so a nightly run at 00:47 UTC
    sees a bar that is minutes old. Scanning it fired signals on "closes"
    that had not happened. Stock bars are dated by the US trading day, so
    the after-close run keeps the finished bar; a manual run during market
    hours drops the unfinished one. (A manual run before 00:00 UTC also drops
    that day's already-finished stock bar; the next nightly run picks it up.)
    """
    today = today_utc or time.strftime("%Y-%m-%d", time.gmtime())
    if rows and rows[-1][0] >= today:
        return rows[:-1]
    return rows


SIGNAL_LOG = DATA / "signal_log.json"


def append_signal_log(signals, now):
    """Append-only record of every signal ever emitted (first sighting wins).

    ledger.py scores this file, so levels stay fixed even if PARAMS change.
    """
    log = json.loads(SIGNAL_LOG.read_text()) if SIGNAL_LOG.exists() else []
    seen = {f"{s['symbol']}|{s['date']}" for s in log}
    added = 0
    for s in signals:
        key = f"{s['symbol']}|{s['date']}"
        if key in seen:
            continue
        log.append({k: s[k] for k in ("symbol", "date", "asset_class", "side",
                                      "entry", "sl", "tp", "atr", "rsi")}
                   | {"first_seen_utc": now,
                      "fundamentals": s.get("fundamentals"),
                      "eligible": s.get("eligible")})
        added += 1
    SIGNAL_LOG.write_text(json.dumps(log, indent=1))
    return added


# ---------------- fundamentals screen + position cap ----------------

def load_fundamentals():
    try:
        return json.loads(FUND_FILE.read_text())
    except Exception:
        return {}


def fundamentals_status(symbol, group, fund):
    """pass / fail / no_data / error (from fundamentals.py) or not_applicable."""
    if group == "crypto":
        return "not_applicable"
    entry = fund.get(symbol)
    return entry["status"] if entry else "no_data"


SKIP_TEXT = {
    "fail": "revenue and/or profit did not rise every year",
    "no_data": "no company financials available (ETF, fund, or Yahoo has none)",
    "error": "financials could not be fetched",
    "not_applicable": "crypto has no revenue or profit",
}


def decorate_signal(sig, group, fund, p=PARAMS):
    """Add the growth-screen verdict and the position-size cap to a signal."""
    status = fundamentals_status(sig["symbol"], group, fund)
    sig["fundamentals"] = status
    sig["eligible"] = BREAKOUT_LIVE and status in ELIGIBLE_FUNDAMENTALS
    sig["skip_reason"] = (None if sig["eligible"] else SKIP_TEXT.get(status, status)
                          if BREAKOUT_LIVE else "breakout rule retired (record only)")
    cap = round(MAX_LOSS_IF_HALVED_PCT / 0.5, 2)       # % of account
    sig["max_position_pct"] = cap
    sig["position_pct"] = round(min(100 / sig["risk_pct"], cap), 2)
    sig["loss_if_halved_pct"] = round(sig["position_pct"] * 0.5, 2)
    sig["loss_at_stop_pct"] = round(sig["position_pct"] * sig["risk_pct"] / 100, 2)
    return sig


# ---------------- nightly per-symbol status log ----------------

SCAN_LOG_DIR = DATA / "scan_log"
SCAN_LOG_COLS = ["bar_date", "scan_date_utc", "symbol", "asset_class", "status",
                 "close", "atr", "rsi", "ema50", "ema200", "don_hi", "trend",
                 "signal", "fundamentals"]


def status_row(symbol, group, rows, scan_date, fund, p=PARAMS):
    """One row describing where `symbol` stood on its last completed bar."""
    base = {"scan_date_utc": scan_date, "symbol": symbol, "asset_class": group,
            "fundamentals": fundamentals_status(symbol, group, fund)}
    if not rows:
        return dict(base, bar_date="", status="no_bars")
    ser = indicators.series(rows, p)
    i = len(rows) - 1
    row = dict(base, bar_date=rows[i][0], close=rows[i][4])
    if not ser["warm"][i]:
        return dict(row, status="warmup")
    c = [r[4] for r in rows]
    cls = indicators.classify(ser, c, i, p)
    return dict(row, status="ok", atr=round(ser["atr"][i], 6),
                rsi=round(ser["rsi"][i], 1), ema50=round(ser["ef"][i], 6),
                ema200=round(ser["es"][i], 6), don_hi=round(ser["don_hi"][i], 6),
                trend=int(cls in ("signal", "uptrend")),
                signal=int(cls == "signal"))


def append_scan_log(rows_in):
    """Append to data/scan_log/YYYY-MM.csv, idempotent across reruns.

    Key: (bar_date, symbol) for rows with a bar; (scan_date_utc, symbol) for
    failures. First sighting wins. Returns the number of rows added.
    """
    SCAN_LOG_DIR.mkdir(exist_ok=True)
    by_month = {}
    for r in rows_in:
        month = (r["bar_date"] or r["scan_date_utc"])[:7]
        by_month.setdefault(month, []).append(r)
    added = 0
    for month, new in by_month.items():
        path = SCAN_LOG_DIR / f"{month}.csv"
        def key_of(rec):
            return (rec["bar_date"] or "F" + rec["scan_date_utc"]) + "|" + rec["symbol"]

        have = {}
        if path.exists():
            with path.open() as f:
                for rec in csv.DictReader(f):
                    have[key_of(rec)] = rec
        for r in new:
            key = key_of(r)
            if key not in have:
                have[key] = {k: r.get(k, "") for k in SCAN_LOG_COLS}
                added += 1
        with path.open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=SCAN_LOG_COLS)
            w.writeheader()
            for rec in sorted(have.values(),
                              key=lambda x: (x["bar_date"] or x["scan_date_utc"], x["symbol"])):
                w.writerow(rec)
    return added


# ---------------- main ----------------

def main():
    wl = json.loads(Path("watchlist.json").read_text())
    fund = load_fundamentals()
    scan_date = time.strftime("%Y-%m-%d", time.gmtime())
    scan_rows = []
    failures = []
    fail_reasons = {}
    signals = []
    for group, syms, sources, min_rows in [
        ("stock", wl.get("stocks", []),
         [("yfinance", stock_yfinance), ("stooq", stock_stooq)], 100),
        ("crypto", wl.get("cryptos", []),
         [("cryptocompare", crypto_cryptocompare),
          ("kraken", crypto_kraken),
          ("ccxt", crypto_ccxt)], 100),
    ]:
        for sym in syms:
            print(f"[{group}] {sym}")
            if sym in COINGECKO_IDS:
                ok, reason = try_sources(sym, [("coingecko", pearl_coingecko)], 100)
            else:
                ok, reason = try_sources(sym, sources, min_rows)
            if not ok:
                failures.append(sym)
                fail_reasons[sym] = reason
                scan_rows.append({"scan_date_utc": scan_date, "symbol": sym,
                                  "asset_class": group, "status": "failed",
                                  "bar_date": "", "fundamentals":
                                  fundamentals_status(sym, group, fund)})
            else:
                rows = []
                with (DATA / f"{sym}.csv").open() as f:
                    for rec in csv.DictReader(f):
                        rows.append((rec["date"], float(rec["open"]),
                                     float(rec["high"]), float(rec["low"]),
                                     float(rec["close"]),
                                     float(rec["volume"])))
                done = completed_bars(rows)
                scan_rows.append(status_row(sym, group, done, scan_date, fund))
                sig = scan_symbol(done)
                if sig:
                    sig["symbol"] = sym
                    sig["asset_class"] = group
                    decorate_signal(sig, group, fund)
                    signals.append(sig)
                    print(f"  *** SIGNAL: {sig['side'].upper()} "
                          f"entry={sig['entry']} sl={sig['sl']} tp={sig['tp']} "
                          f"growth-screen={sig['fundamentals']} "
                          f"eligible={sig['eligible']}")
            time.sleep(2)

    total = len(wl.get("stocks", [])) + len(wl.get("cryptos", []))
    now = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())
    Path("data/status.json").write_text(json.dumps(
        {"updated_utc": now, "ok": total - len(failures), "total": total,
         "failed": failures, "fail_reasons": fail_reasons,
         "signals_found": len(signals),
         "signals_eligible": sum(1 for s in signals if s["eligible"]),
         # growth-screen data health: if pass+fail is 0 the financials fetch
         # is broken and every stock breakout is being skipped
         "fundamentals": {k: sum(1 for s in wl.get("stocks", [])
                                 if fund.get(s, {}).get("status", "missing") == k)
                          for k in ("pass", "fail", "no_data", "error", "missing")}},
        indent=2))
    Path("data/signals.json").write_text(json.dumps(
        {"scanned_utc": now, "strategy": "daily trend-breakout v1",
         "params": PARAMS, "signals": signals}, indent=2))
    added = append_signal_log(signals, now)
    print(f"signal_log: {added} new")
    print(f"scan_log: {append_scan_log(scan_rows)} new rows")
    print(json.dumps({"failures": failures, "signals": len(signals)}))


if __name__ == "__main__":
    main()
