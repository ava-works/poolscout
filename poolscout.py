#!/usr/bin/env python3
"""PoolScout — an autonomous new-pool scout for Solana.

Every run, PoolScout:
  1. Scans newly created Solana liquidity pools via the CoinGecko API
     (onchain megafilter + trending pools).
  2. Screens each pool against a fixed set of hard rules (liquidity floor,
     pool age window, trading activity, sell pressure, mint/freeze
     authority, holder concentration, ...). Every rejection is logged
     with the rule that fired and the exact value that fired it.
  3. For pools that pass every rule, writes a briefing in which every
     number is copied from a CoinGecko API response and cited to the
     endpoint it came from. Nothing is estimated or invented; when the
     API does not report a field, the briefing says so.
  4. Persists the full decision log (SQLite + JSONL) and regenerates the
     public dashboard (docs/index.html + docs/data.json).

PoolScout never trades and never holds keys to a wallet. It reads public
market data and writes down its reasoning. That is the whole job.

Usage:
    COINGECKO_API_KEY=... python3 poolscout.py scan     # one scan + publish
    python3 poolscout.py status                          # log summary

The API key is read from the COINGECKO_API_KEY environment variable, or
from a KEY=VALUE file named by POOLSCOUT_KEY_FILE. It is never written
to the repo, the logs, or the dashboard.
"""

import json
import os
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
DOCS = ROOT / "docs"
API_BASE = "https://pro-api.coingecko.com/api/v3"
NETWORK = "solana"

# ---------------------------------------------------------------- rules ---
# Hard rules. A pool must pass every rule to reach a briefing. The values
# below are the whole strategy; there is no model and no discretion.
RULES = {
    "min_reserve_usd": 15_000,        # R1  liquidity floor
    "min_age_minutes": 30,            # R2  too young to judge
    "max_age_hours": 72,              # R2  outside "new pool" scope
    "min_tx_h1": 20,                  # R3  real trading activity
    "min_unique_traders_h1": 10,      # R3
    "max_sell_share_h1": 0.65,        # R4  sell pressure
    "min_volume_h24_usd": 5_000,      # R5  volume sanity
    "max_volume_reserve_ratio": 50,   # R5  wash-trade guard
    "max_abs_price_change_h1_pct": 150,  # R6 already pumped / dumped
    "max_top10_holder_pct": 40,       # R10 holder concentration
    "min_holders": 100,               # R11
    "max_developer_holding_pct": 5,   # R12
    "min_gt_score": 40,               # R13 GeckoTerminal score, if reported
}


def load_key() -> str:
    key = os.environ.get("COINGECKO_API_KEY", "").strip()
    if key:
        return key
    key_file = os.environ.get("POOLSCOUT_KEY_FILE", "")
    if key_file and Path(key_file).exists():
        for line in Path(key_file).read_text().splitlines():
            if "=" in line:
                name, value = line.split("=", 1)
                if "KEY" in name.upper():
                    return value.strip()
    raise SystemExit("Set COINGECKO_API_KEY (see .env.example).")


class CoinGecko:
    """Minimal REST client. Records every call so briefings can cite it."""

    def __init__(self, key: str):
        self.key = key
        self.calls = []  # (endpoint, status) for the run record

    def get(self, path: str):
        req = urllib.request.Request(
            API_BASE + path,
            headers={"x-cg-pro-api-key": self.key, "accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                self.calls.append((path, resp.status))
                return json.load(resp)
        except urllib.error.HTTPError as exc:
            self.calls.append((path, exc.code))
            if exc.code == 429:
                time.sleep(5)
                return self.get(path)
            return None
        except Exception:
            self.calls.append((path, 0))
            return None


def fnum(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_ts(text):
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


# ------------------------------------------------------------- scanning ---
def fetch_candidates(cg: CoinGecko):
    """Three views of 'new Solana pools', deduped by pool address.

    A. Newest pools that already hold some liquidity (megafilter,
       pool_created_at_desc, reserve floor) — catches launches early.
    B. Young pools the market is actually trading (megafilter,
       h24_volume_usd_desc, higher reserve floor; age filtered locally).
    C. Trending pools — what attention is flowing to right now.
    """
    sources = []
    for page in (1, 2, 3):
        sources.append((
            "megafilter:newest",
            f"/onchain/pools/megafilter?page={page}&networks={NETWORK}"
            f"&sort=pool_created_at_desc&reserve_in_usd_min=3000&include=base_token,dex",
        ))
    for page in (1, 2, 3):
        sources.append((
            "megafilter:volume",
            f"/onchain/pools/megafilter?page={page}&networks={NETWORK}"
            f"&sort=h24_volume_usd_desc&reserve_in_usd_min=20000&include=base_token,dex",
        ))
    sources.append((
        "trending_pools",
        f"/onchain/networks/{NETWORK}/trending_pools?page=1&include=base_token,dex",
    ))

    pools = {}
    for source, path in sources:
        payload = cg.get(path)
        if not payload:
            continue
        included = {item["id"]: item for item in payload.get("included", [])}
        for item in payload.get("data", []):
            attrs = item.get("attributes", {})
            address = attrs.get("address")
            if not address or address in pools:
                continue
            rel = item.get("relationships", {})
            base_id = rel.get("base_token", {}).get("data", {}).get("id", "")
            base = included.get(base_id, {}).get("attributes", {})
            dex_id = rel.get("dex", {}).get("data", {}).get("id", "")
            pools[address] = {
                "pool_address": address,
                "name": attrs.get("name"),
                "dex": dex_id,
                "source": source,
                "base_token_address": base.get("address")
                or base_id.removeprefix(f"{NETWORK}_"),
                "base_symbol": base.get("symbol"),
                "base_name": base.get("name"),
                "pool_created_at": attrs.get("pool_created_at"),
                "reserve_in_usd": fnum(attrs.get("reserve_in_usd")),
                "fdv_usd": fnum(attrs.get("fdv_usd")),
                "market_cap_usd": fnum(attrs.get("market_cap_usd")),
                "base_token_price_usd": fnum(attrs.get("base_token_price_usd")),
                "volume_usd": {k: fnum(v) for k, v in (attrs.get("volume_usd") or {}).items()},
                "price_change_percentage": {
                    k: fnum(v) for k, v in (attrs.get("price_change_percentage") or {}).items()
                },
                "transactions": attrs.get("transactions") or {},
            }
    return list(pools.values())


# --------------------------------------------------------------- rules ----
def check_pool_rules(pool, now):
    """Pool-level rules R1-R6. Returns list of (rule, detail) failures."""
    fails = []
    reserve = pool["reserve_in_usd"]
    if reserve is None:
        fails.append(("R1-liquidity", "reserve_in_usd not reported"))
    elif reserve < RULES["min_reserve_usd"]:
        fails.append(("R1-liquidity",
                      f"reserve ${reserve:,.0f} < floor ${RULES['min_reserve_usd']:,}"))

    created = parse_ts(pool["pool_created_at"])
    if created is None:
        fails.append(("R2-age", "pool_created_at not reported"))
        pool["age_minutes"] = None
    else:
        age_min = (now - created).total_seconds() / 60
        pool["age_minutes"] = round(age_min, 1)
        if age_min < RULES["min_age_minutes"]:
            fails.append(("R2-age", f"age {age_min:.0f}m < {RULES['min_age_minutes']}m minimum"))
        elif age_min > RULES["max_age_hours"] * 60:
            fails.append(("R2-age", f"age {age_min/60:.1f}h > {RULES['max_age_hours']}h scope"))

    tx1 = pool["transactions"].get("h1") or {}
    buys, sells = tx1.get("buys") or 0, tx1.get("sells") or 0
    unique = tx1.get("unique_traders")
    if buys + sells < RULES["min_tx_h1"]:
        fails.append(("R3-activity", f"h1 transactions {buys + sells} < {RULES['min_tx_h1']}"))
    if unique is not None and unique < RULES["min_unique_traders_h1"]:
        fails.append(("R3-activity",
                      f"h1 unique traders {unique} < {RULES['min_unique_traders_h1']}"))

    if buys + sells > 0:
        sell_share = sells / (buys + sells)
        pool["sell_share_h1"] = round(sell_share, 3)
        if sell_share > RULES["max_sell_share_h1"]:
            fails.append(("R4-sell-pressure",
                          f"h1 sell share {sell_share:.0%} > {RULES['max_sell_share_h1']:.0%} "
                          f"({sells} sells / {buys} buys)"))

    vol24 = pool["volume_usd"].get("h24")
    if vol24 is None:
        fails.append(("R5-volume", "h24 volume not reported"))
    elif vol24 < RULES["min_volume_h24_usd"]:
        fails.append(("R5-volume", f"h24 volume ${vol24:,.0f} < ${RULES['min_volume_h24_usd']:,}"))
    elif reserve:
        ratio = vol24 / reserve
        if ratio > RULES["max_volume_reserve_ratio"]:
            fails.append(("R5-volume",
                          f"h24 volume/reserve {ratio:.0f}x > {RULES['max_volume_reserve_ratio']}x "
                          "(wash-trade guard)"))

    change1 = pool["price_change_percentage"].get("h1")
    if change1 is not None and abs(change1) > RULES["max_abs_price_change_h1_pct"]:
        fails.append(("R6-price-move",
                      f"h1 price change {change1:+.0f}% beyond "
                      f"±{RULES['max_abs_price_change_h1_pct']}%"))
    return fails


def check_token_rules(info):
    """Token-level rules R7-R13 from /tokens/{address}/info."""
    fails, notes = [], []
    if info is None:
        return [("R7-token-info", "token info endpoint returned no data")], notes

    mint = info.get("mint_authority")
    if mint != "no":
        fails.append(("R7-mint-authority", f"mint_authority={mint!r} (must be 'no')"))
    freeze = info.get("freeze_authority")
    if freeze != "no":
        fails.append(("R8-freeze-authority", f"freeze_authority={freeze!r} (must be 'no')"))

    honeypot = info.get("is_honeypot")
    if honeypot == "yes":
        fails.append(("R9-honeypot", "is_honeypot='yes'"))
    elif honeypot != "no":
        notes.append(f"honeypot status reported as {honeypot!r} by CoinGecko")

    holders = info.get("holders") or {}
    dist = holders.get("distribution_percentage") or {}
    top10 = fnum(dist.get("top_10"))
    if top10 is None:
        fails.append(("R10-concentration", "top-10 holder share not reported"))
    elif top10 > RULES["max_top10_holder_pct"]:
        fails.append(("R10-concentration",
                      f"top 10 holders own {top10:.1f}% > {RULES['max_top10_holder_pct']}%"))

    count = holders.get("count")
    if count is None:
        fails.append(("R11-holders", "holder count not reported"))
    elif count < RULES["min_holders"]:
        fails.append(("R11-holders", f"{count} holders < {RULES['min_holders']}"))

    dev = fnum(info.get("developer_holding_percentage"))
    if dev is not None and dev > RULES["max_developer_holding_pct"]:
        fails.append(("R12-developer-holding",
                      f"developer holds {dev:.1f}% > {RULES['max_developer_holding_pct']}%"))

    score = fnum(info.get("gt_score"))
    if score is not None and score < RULES["min_gt_score"]:
        fails.append(("R13-gt-score", f"gt_score {score:.0f} < {RULES['min_gt_score']}"))
    return fails, notes


def score_pool(pool, info):
    """Transparent 0-100 ranking score for survivors. Documented in README."""
    reserve = pool["reserve_in_usd"] or 0
    holders = (info.get("holders") or {}).get("count") or 0
    gt = fnum(info.get("gt_score")) or 0
    tx1 = pool["transactions"].get("h1") or {}
    buys, sells = tx1.get("buys") or 0, tx1.get("sells") or 0
    buy_share = buys / (buys + sells) if buys + sells else 0
    parts = {
        "liquidity (log scale, cap $1M)": min(30, 30 * (len(str(int(reserve))) - 4) / 2) if reserve > 10_000 else 0,
        "holders (cap 5,000)": min(25, 25 * holders / 5000),
        "GT score": 25 * gt / 100,
        "h1 buy share": 20 * buy_share,
    }
    return round(sum(parts.values()), 1), {k: round(v, 1) for k, v in parts.items()}


# ------------------------------------------------------------- storage ----
def open_db():
    DATA.mkdir(exist_ok=True)
    db = sqlite3.connect(DATA / "poolscout.db")
    db.execute("""CREATE TABLE IF NOT EXISTS runs (
        run_id TEXT PRIMARY KEY, started_at TEXT, finished_at TEXT,
        scanned INTEGER, rejected INTEGER, passed INTEGER, api_calls INTEGER)""")
    db.execute("""CREATE TABLE IF NOT EXISTS decisions (
        run_id TEXT, pool_address TEXT, base_symbol TEXT, verdict TEXT,
        score REAL, reasons TEXT, snapshot TEXT,
        PRIMARY KEY (run_id, pool_address))""")
    return db


def append_jsonl(path, record):
    with open(path, "a") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


# ------------------------------------------------------------ briefing ----
def fmt_usd(value):
    if value is None:
        return "not reported"
    if abs(value) >= 1_000_000:
        return f"${value/1_000_000:.2f}M"
    if abs(value) >= 1_000:
        return f"${value/1_000:.1f}k"
    return f"${value:,.2f}"


def briefing_markdown(run_id, pool, info, score, score_parts, notes):
    """Every number below is copied from an API response; the endpoint is
    named next to the figures it supplied."""
    holders = info.get("holders") or {}
    dist = holders.get("distribution_percentage") or {}
    tx1 = pool["transactions"].get("h1") or {}
    lines = [
        f"## {pool['base_symbol'] or pool['name']} — score {score}/100",
        "",
        f"- Pool: `{pool['pool_address']}` on {pool['dex'] or 'unknown DEX'} "
        f"([GeckoTerminal](https://www.geckoterminal.com/solana/pools/{pool['pool_address']}))",
        f"- Base token: `{pool['base_token_address']}`"
        + (f" ({info.get('name')})" if info.get("name") else ""),
        f"- Pool created: {pool['pool_created_at']} "
        f"(age at scan: {pool['age_minutes'] / 60:.1f} h)",
        "",
        "From CoinGecko `GET /onchain/pools/megafilter` / trending pools:",
        f"- Liquidity (reserve): {fmt_usd(pool['reserve_in_usd'])}",
        f"- FDV: {fmt_usd(pool['fdv_usd'])} · Market cap: {fmt_usd(pool['market_cap_usd'])}",
        f"- Price: ${pool['base_token_price_usd']:.8f}".rstrip('0').rstrip('.') if pool["base_token_price_usd"]
        else "- Price: not reported",
        f"- Volume h1 {fmt_usd(pool['volume_usd'].get('h1'))} · "
        f"h24 {fmt_usd(pool['volume_usd'].get('h24'))}",
        f"- Price change h1 {pool['price_change_percentage'].get('h1')}% · "
        f"h24 {pool['price_change_percentage'].get('h24')}%",
        f"- Transactions h1: {tx1.get('buys')} buys / {tx1.get('sells')} sells, "
        f"{tx1.get('unique_traders')} unique traders",
        "",
        f"From CoinGecko `GET /onchain/networks/solana/tokens/{{address}}/info`:",
        f"- Mint authority: {info.get('mint_authority')} · "
        f"Freeze authority: {info.get('freeze_authority')} · "
        f"Honeypot: {info.get('is_honeypot')}",
        f"- Holders: {holders.get('count')} · top 10 own {fnum(dist.get('top_10')):.1f}% · "
        f"developer holds {info.get('developer_holding_percentage')}%",
        f"- GT score: {fnum(info.get('gt_score')):.1f}" if fnum(info.get('gt_score')) is not None else "- GT score: not reported",
    ]
    if info.get("description"):
        lines += ["", f"> {info['description'][:280]}"]
    lines += ["", "Score breakdown: " + ", ".join(f"{k} {v}" for k, v in score_parts.items())]
    for note in notes:
        lines.append(f"- Note: {note}")
    lines += ["", "_Data by CoinGecko. Screening only — not financial advice._", ""]
    return "\n".join(lines)


# ----------------------------------------------------------------- run ----
def scan():
    started = datetime.now(timezone.utc)
    run_id = started.strftime("%Y%m%dT%H%M%SZ")
    cg = CoinGecko(load_key())
    candidates = fetch_candidates(cg)
    now = datetime.now(timezone.utc)

    decisions, briefings = [], []
    for pool in candidates:
        fails = check_pool_rules(pool, now)
        info, notes = None, []
        if not fails:
            payload = cg.get(
                f"/onchain/networks/{NETWORK}/tokens/{pool['base_token_address']}/info")
            info = (payload or {}).get("data", {}).get("attributes")
            token_fails, notes = check_token_rules(info)
            fails += token_fails
        verdict = "pass" if not fails else "reject"
        score, parts = (score_pool(pool, info) if verdict == "pass" else (None, None))
        record = {
            "run_id": run_id,
            "pool_address": pool["pool_address"],
            "base_symbol": pool["base_symbol"],
            "base_token_address": pool["base_token_address"],
            "dex": pool["dex"],
            "source": pool["source"],
            "verdict": verdict,
            "score": score,
            "reasons": [f"{rule}: {detail}" for rule, detail in fails],
            "reserve_in_usd": pool["reserve_in_usd"],
            "age_minutes": pool.get("age_minutes"),
            "pool_created_at": pool["pool_created_at"],
        }
        decisions.append(record)
        if verdict == "pass":
            briefings.append({
                "run_id": run_id,
                "symbol": pool["base_symbol"],
                "score": score,
                "markdown": briefing_markdown(run_id, pool, info, score, parts, notes),
            })

    briefings.sort(key=lambda b: -b["score"])
    finished = datetime.now(timezone.utc)
    run_record = {
        "run_id": run_id,
        "started_at": started.isoformat(),
        "finished_at": finished.isoformat(),
        "scanned": len(candidates),
        "rejected": sum(1 for d in decisions if d["verdict"] == "reject"),
        "passed": len(briefings),
        "api_calls": len(cg.calls),
        "api_errors": sum(1 for _, s in cg.calls if s != 200),
    }

    db = open_db()
    db.execute("INSERT OR REPLACE INTO runs VALUES (?,?,?,?,?,?,?)",
               (run_id, run_record["started_at"], run_record["finished_at"],
                run_record["scanned"], run_record["rejected"],
                run_record["passed"], run_record["api_calls"]))
    for d in decisions:
        db.execute("INSERT OR REPLACE INTO decisions VALUES (?,?,?,?,?,?,?)",
                   (run_id, d["pool_address"], d["base_symbol"], d["verdict"],
                    d["score"], json.dumps(d["reasons"]), json.dumps(d)))
    db.commit()
    db.close()

    append_jsonl(DATA / "runs.jsonl", run_record)
    for d in decisions:
        append_jsonl(DATA / "decisions.jsonl", d)
    if briefings:
        brief_dir = DATA / "briefings"
        brief_dir.mkdir(exist_ok=True)
        text = f"# PoolScout briefing — run {run_id}\n\n" + "\n".join(
            b["markdown"] for b in briefings)
        (brief_dir / f"{run_id}.md").write_text(text)

    print(json.dumps(run_record, indent=1))
    publish()
    return run_record


def publish():
    """Regenerate the public dashboard from the decision log."""
    from dashboard import build_site  # local module, keeps this file focused
    build_site(ROOT)


def status():
    db = open_db()
    rows = db.execute(
        "SELECT run_id, scanned, rejected, passed FROM runs ORDER BY run_id").fetchall()
    total = db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0]
    print(f"{len(rows)} runs, {total} decisions logged")
    for row in rows[-10:]:
        print(row)


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else "scan"
    if command == "scan":
        scan()
    elif command == "status":
        status()
    else:
        raise SystemExit(__doc__)
