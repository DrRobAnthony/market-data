"""Dates to stay out of: company earnings reports and crypto token unlocks.

earnings(symbol) -> sorted ISO dates (past and upcoming) from Yahoo, or None if Yahoo has none.
unlocks(symbol)  -> sorted ISO dates of cliff unlocks from DefiLlama's public emissions files,
                    [] for coins with no team/investor unlock schedule, None if not covered.
Only "cliff" unlocks (a block of tokens released on one day) count. Tokens that trickle out daily
("linear") have no single date to avoid. None means unknown: the email says so.
"""
import json
import time
import urllib.request

BASE = "https://defillama-datasets.llama.fi/"
NO_SCHEDULE = {"BTC", "ETH", "DOGE", "BCH", "ZEC"}      # mined or issued, nothing locked to release
SLUGS = {"SOL": ["solana"], "XRP": ["ripple", "xrp"], "LINK": ["chainlink"], "AVAX": ["avalanche"],
         "DOT": ["polkadot"], "ATOM": ["cosmos", "cosmos-hub"], "UNI": ["uniswap"], "AAVE": ["aave"],
         "NEAR": ["near", "near-protocol"], "FIL": ["filecoin"], "ALGO": ["algorand"], "ARB": ["arbitrum"],
         "OP": ["optimism", "optimism-foundation"], "INJ": ["injective"], "SUI": ["sui"],
         "HYPE": ["hyperliquid"], "ENA": ["ethena"], "ETHFI": ["ether.fi", "etherfi", "ether-fi"],
         "ONDO": ["ondo-finance", "ondo"], "PENDLE": ["pendle"], "TAO": ["bittensor"],
         "VVV": ["venice", "venice-ai"], "GRASS": ["grass"], "VIRTUAL": ["virtuals-protocol", "virtuals"],
         "JUP": ["jupiter"], "AERO": ["aerodrome"], "JTO": ["jito"], "SYRUP": ["maple", "maple-finance"]}
_cache = {}


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


def _iso(ts):
    return time.strftime("%Y-%m-%d", time.gmtime(int(ts)))


def parse_unlocks(js):
    meta = js.get("metadata") or {}
    out = {_iso(e["timestamp"]) for e in meta.get("events") or []
           if e.get("timestamp") and e.get("unlockType") == "cliff"}
    out |= {_iso(e["timestamp"]) for e in meta.get("unlockEvents") or []
            if e.get("timestamp") and e.get("cliffAllocations")}
    return sorted(out)


def unlocks(symbol):
    if symbol in NO_SCHEDULE:
        return []
    if symbol not in _cache:
        _cache[symbol] = None
        for slug in SLUGS.get(symbol, []):
            try:
                _cache[symbol] = parse_unlocks(_get(BASE + "emissions/" + slug))
                break
            except Exception as e:
                print(f"  unlocks {symbol} ({slug}): {str(e)[:80]}")
    return _cache[symbol]


def earnings(symbol):
    if symbol not in _cache:
        dates = set()
        try:
            import yfinance as yf
            t = yf.Ticker(symbol)
            try:
                cal = t.calendar or {}
                dates |= {str(d)[:10] for d in cal.get("Earnings Date") or []}
            except Exception as e:
                print(f"  earnings calendar {symbol}: {str(e)[:80]}")
            try:
                df = t.get_earnings_dates(limit=12)
                if df is not None:
                    dates |= {str(d)[:10] for d in df.index}
            except Exception as e:
                print(f"  earnings dates {symbol}: {str(e)[:80]}")
        except ImportError:
            pass
        _cache[symbol] = sorted(dates) or None
    return _cache[symbol]


if __name__ == "__main__":
    # nightly coverage check, so a dead data source shows up instead of failing quietly
    today = time.strftime("%Y-%m-%d", time.gmtime())
    fund = json.load(open("data/fundamentals.json"))
    out = {"checked_utc": today, "earnings": {}, "unlocks": {}}
    for s in sorted(k for k, v in fund.items() if v.get("status") == "pass"):
        d = earnings(s)
        out["earnings"][s] = "unknown" if d is None else next((x for x in d if x >= today), "none scheduled")
    for s in json.load(open("watchlist.json"))["cryptos"]:
        d = unlocks(s)
        out["unlocks"][s] = "unknown" if d is None else next((x for x in d if x >= today), "none scheduled")
    json.dump(out, open("data/event_check.json", "w"), indent=1)
    print(json.dumps(out))
