"""DeFi risk watch (DefiLlama public API). Context and risk flags only: nothing
here has been shown to predict price. Writes data/defi.json.

For every coin on the crypto watchlist it finds the matching DefiLlama protocol
or chain (by token symbol) and reports total value locked (TVL) and its 7/30-day
change. It also lists hacks from the last 30 days and the stablecoin supply trend.
"""
import json, signal, time, urllib.request, urllib.parse
from pathlib import Path

DATA = Path("data")
UA = {"User-Agent": "Mozilla/5.0 (personal data pipeline)"}
HOLDINGS_FILE = DATA / "holdings.json"
# Symbol matching is unreliable for these (same ticker, different project, or TVL
# that says nothing about the coin), so they get no DeFi data rather than wrong data.
NO_MATCH = {"NEST", "KNTQ", "KLED", "BNKR", "SERV", "VVV"}
# Matched by DefiLlama chain name (not ticker), because ticker matching picked wrong projects.
CHAIN_NAME = {"BTC": "Bitcoin", "DOT": "Polkadot", "TAO": "Bittensor"}
# No DefiLlama listing of its own: watched through hack names only.
HACK_NAME_ONLY = {"PEARL": ["pearl research", "pearl"]}
TVL_DROP_FLAG = -25.0      # % over 30 days
HACK_DAYS = 30


def get(url, timeout=60):
    last = None
    def _alarm(*_):
        raise TimeoutError("hard 100s limit")
    for i in range(2):
        try:
            signal.signal(signal.SIGALRM, _alarm)
            signal.alarm(100)
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read())
        except Exception as e:
            last = e
            time.sleep(3)
        finally:
            signal.alarm(0)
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
    chain_hack_watch = {}   # chain name (lower) -> symbol, for hack matching by chain
    chain_names_avail = {c.get("name"): c for c in chains}
    for s in syms:
        s_up = s.upper()
        if s_up in NO_MATCH:
            continue
        rec = None
        if s_up in CHAIN_NAME:
            cn = CHAIN_NAME[s_up]
            chain_hack_watch[cn.lower()] = s
            try:
                ser = chain_series(cn)
                now = ser[-1][1]
                d7 = next((v for t, v in reversed(ser) if t <= ser[-1][0] - 7 * 86400), None)
                d30 = next((v for t, v in reversed(ser) if t <= ser[-1][0] - 30 * 86400), None)
                rec = {"kind": "chain", "name": cn, "tvl_usd": round(now),
                       "chg_7d_pct": pct(now, d7), "chg_30d_pct": pct(now, d30),
                       "note": "chain-level DeFi TVL, not the coin's price"}
                print("CHAIN", flush=True) if False else print("CHAIN", s_up, cn, "points", len(ser), "now", round(now), "7d", pct(now, d7), "30d", pct(now, d30),
                      "listed" if cn in chain_names_avail else "NOT in /v2/chains")
            except Exception as e:
                out["errors"].append(f"{s} chain series ({cn}): {e}")
            if rec:
                rec["held"] = s in held
                out["coins"][s] = rec
                if rec["chg_30d_pct"] is not None and rec["chg_30d_pct"] <= TVL_DROP_FLAG and s in held:
                    out["alerts"].append(f"{s}: {cn} chain TVL down {rec['chg_30d_pct']}% in 30 days")
            continue
        if s_up in HACK_NAME_ONLY:
            continue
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
                if not hit:
                    for sym, names in HACK_NAME_ONLY.items():
                        if any(nl == x or nl.startswith(x + " ") for x in names):
                            hit = sym
                if not hit:
                    # Bitcoin/Polkadot/Bittensor only: a hack on that chain
                    for c in chs:
                        if c and c.lower() in chain_hack_watch:
                            hit = chain_hack_watch[c.lower()]
                            break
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

    out["watched_by_hack_name_only"] = sorted(HACK_NAME_ONLY)
    out["not_covered"] = sorted(NO_MATCH)
    for q in ("pearl", "bittensor", "polkadot"):
        print("PROTOCOLS containing", q, [(p.get("name"), p.get("symbol"), round(p.get("tvl") or 0)) for p in protocols if q in (p.get("name") or "").lower()][:8])
    if not out["coins"] and not out["hacks_recent"]:
        out["ok"] = False
    DATA.mkdir(exist_ok=True)
    if not out["ok"] and (DATA / "defi.json").exists():
        # DefiLlama unreachable tonight: keep the last good file, just record the failure
        old = json.loads((DATA / "defi.json").read_text())
        old["errors"] = out["errors"]
        old["stale_note"] = "DefiLlama unreachable on " + out["updated_utc"] + "; data below is from " + str(old.get("updated_utc"))
        (DATA / "defi.json").write_text(json.dumps(old, indent=1))
        print("DefiLlama unreachable; kept previous data", out["errors"])
        return
    (DATA / "defi.json").write_text(json.dumps(out, indent=1))
    print(json.dumps({k: (len(v) if isinstance(v, (list, dict)) else v) for k, v in out.items()}))
    print("coins matched:", sorted(out["coins"]))
    print("alerts:", out["alerts"])
    print("errors:", out["errors"])


if __name__ == "__main__":
    main()
