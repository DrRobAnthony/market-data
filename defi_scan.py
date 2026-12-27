"""DeFi risk watch (DefiLlama public API). Context and risk flags only: nothing
here has been shown to predict price. Writes data/defi.json.

For every coin on the crypto watchlist it finds the matching DefiLlama protocol
or chain (by token symbol) and reports total value locked (TVL) and its 7/30-day
change. It also lists hacks from the last 30 days and the stablecoin supply trend.
"""
import json, time, urllib.request, urllib.parse
from pathlib import Path

DATA = Path("data")
UA = {"User-Agent": "Mozilla/5.0 (personal data pipeline)"}
HOLDINGS_FILE = DATA / "holdings.json"
# Symbol matching is unreliable for these (same ticker, different project, or TVL
# that says nothing about the coin), so they get no DeFi data rather than wrong data.
NO_MATCH = {"BTC", "DOT", "TAO", "PEARL", "NEST", "KNTQ", "KLED", "BNKR", "SERV", "VVV"}
TVL_DROP_FLAG = -25.0      # % over 30 days
HACK_DAYS = 30


def get(url, timeout=60):
    last = None
    for i in range(3):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read())
        except Exception as e:
            last = e
            time.sleep(5 * (i + 1))
    raise RuntimeError(f"{url}: {last}")


def pct(new, old):
    return round((new / old - 1) * 100, 1) if old and old > 0 else None


def chain_series(name):
    js = get("https://api.llama.fi/v2/historicalChainTVL/" + urllib.parse.quote(name))
    return [(int(x["date"]), float(x["tvl"])) for x in js if x.get("tvl")]


def main():
    wl = json.loads(Path("watchlist.json").read_text())
    syms = wl.get("cryptos", [])
    held = set()
    if HOLDINGS_FILE.exists():
        held = set(json.loads(HOLDINGS_FILE.read_text()).get("holdings", []))
    out = {"ok": True, "updated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "errors": [], "coins": {}, "hacks_recent": [], "stablecoins": None,
           "alerts": [], "note": "context and risk flags only; not shown to predict price"}

    protocols, chains = [], []
    try:
        protocols = get("https://api.llama.fi/protocols")
    except Exception as e:
        out["errors"].append(f"protocols: {e}")
    try:
        chains = get("https://api.llama.fi/v2/chains")
    except Exception as e:
        out["errors"].append(f"chains: {e}")

    by_sym = {}
    for p in protocols:
        s = (p.get("symbol") or "").upper()
        if s and s != "-" and (p.get("tvl") or 0) > 0:
            if s not in by_sym or p["tvl"] > by_sym[s]["tvl"]:
                by_sym[s] = p
    chain_by_sym = {}
    for c in chains:
        s = (c.get("tokenSymbol") or "").upper()
        if s and (c.get("tvl") or 0) > 0:
            if s not in chain_by_sym or c["tvl"] > chain_by_sym[s]["tvl"]:
                chain_by_sym[s] = c

    watch_names = {}
    for s in syms:
        s_up = s.upper()
        if s_up in NO_MATCH:
            continue
        rec = None
        # a chain's own coin (ETH, NEAR, SOL...) -> chain TVL; otherwise a protocol token
        if s_up in chain_by_sym:
            c = chain_by_sym[s_up]
            try:
                ser = chain_series(c["name"])
                now = ser[-1][1]
                d7 = next((v for t, v in reversed(ser) if t <= ser[-1][0] - 7 * 86400), None)
                d30 = next((v for t, v in reversed(ser) if t <= ser[-1][0] - 30 * 86400), None)
                rec = {"kind": "chain", "name": c["name"], "tvl_usd": round(now),
                       "chg_7d_pct": pct(now, d7), "chg_30d_pct": pct(now, d30)}
            except Exception as e:
                out["errors"].append(f"{s} chain series: {e}")
        if rec is None and s_up in by_sym:
            p = by_sym[s_up]
            tvl = p["tvl"]
            d7, d30 = p.get("change_7d"), p.get("change_1m")
            rec = {"kind": "protocol", "name": p.get("name"), "category": p.get("category"),
                   "tvl_usd": round(tvl), "chg_7d_pct": round(d7, 1) if d7 is not None else None,
                   "chg_30d_pct": round(d30, 1) if d30 is not None else None}
        if rec:
            rec["held"] = s in held
            out["coins"][s] = rec
            watch_names[rec["name"].lower()] = s
            if rec["chg_30d_pct"] is not None and rec["chg_30d_pct"] <= TVL_DROP_FLAG and s in held:
                out["alerts"].append(f"{s}: {rec['name']} TVL down {rec['chg_30d_pct']}% in 30 days")

    try:
        hacks = get("https://api.llama.fi/hacks")
        cutoff = time.time() - HACK_DAYS * 86400
        for h in hacks:
            if (h.get("date") or 0) >= cutoff:
                nm = (h.get("name") or "")
                nl = nm.lower().strip()
                hit = next((s for n, s in watch_names.items()
                            if n and (nl == n or nl.startswith(n + " ") or n.startswith(nl + " "))), None)
                chs = h.get("chain") or []
                if isinstance(chs, str):
                    chs = [chs]
                item = {"date": time.strftime("%Y-%m-%d", time.gmtime(h["date"])), "name": nm,
                        "amount_usd": h.get("amount"), "chains": chs, "technique": h.get("technique"),
                        "watchlist_coin": hit}
                out["hacks_recent"].append(item)
                if hit and hit in held:
                    out["alerts"].append(f"HACK: {nm} ({item['date']}, ${h.get('amount')}) matches {hit}, which you hold")
        out["hacks_recent"].sort(key=lambda x: x["date"], reverse=True)
    except Exception as e:
        out["errors"].append(f"hacks: {e}")

    try:
        ch = get("https://stablecoins.llama.fi/stablecoincharts/all")
        ser = [(int(x["date"]), float((x.get("totalCirculatingUSD") or x.get("totalCirculating") or {}).get("peggedUSD", 0)))
               for x in ch]
        ser = [x for x in ser if x[1] > 0]
        now = ser[-1][1]
        d7 = next((v for t, v in reversed(ser) if t <= ser[-1][0] - 7 * 86400), None)
        d30 = next((v for t, v in reversed(ser) if t <= ser[-1][0] - 30 * 86400), None)
        out["stablecoins"] = {"total_usd": round(now), "chg_7d_pct": pct(now, d7),
                              "chg_30d_pct": pct(now, d30)}
    except Exception as e:
        out["errors"].append(f"stablecoins: {e}")

    if not out["coins"] and not out["hacks_recent"]:
        out["ok"] = False
    DATA.mkdir(exist_ok=True)
    (DATA / "defi.json").write_text(json.dumps(out, indent=1))
    print(json.dumps({k: (len(v) if isinstance(v, (list, dict)) else v) for k, v in out.items()}))
    print("coins matched:", sorted(out["coins"]))
    print("alerts:", out["alerts"])
    print("errors:", out["errors"])


if __name__ == "__main__":
    main()
