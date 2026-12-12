#!/usr/bin/env python3
"""Regenerates docs/index.html + docs/data.json from the decision log.

The page is fully static: every number on it was written by poolscout.py
from a CoinGecko API response during a scan run. The git history of
docs/ is therefore also the agent's public run history.
"""

import html
import re
import json
import sqlite3
from collections import Counter
from pathlib import Path

RULE_TEXT = [
    ("R1-liquidity", "Liquidity floor", "Pool reserve must be at least $15,000."),
    ("R2-age", "Age window", "Pool must be 30 minutes to 72 hours old — old enough to judge, still new."),
    ("R3-activity", "Trading activity", "At least 20 transactions and 10 unique traders in the last hour."),
    ("R4-sell-pressure", "Sell pressure", "Sells may be at most 65% of last hour's transactions."),
    ("R5-volume", "Volume sanity", "24h volume at least $5,000 and at most 50x the reserve (wash-trade guard)."),
    ("R6-price-move", "Price move", "Last hour's price change within ±150% — not already pumped or dumped."),
    ("R7-mint-authority", "Mint authority", "Must be renounced ('no'). A live mint authority can inflate supply."),
    ("R8-freeze-authority", "Freeze authority", "Must be renounced ('no'). A live freeze authority can trap holders."),
    ("R9-honeypot", "Honeypot", "CoinGecko must not flag the token as a honeypot."),
    ("R10-concentration", "Holder concentration", "Top 10 holders own at most 40% of supply."),
    ("R11-holders", "Holder count", "At least 100 holders."),
    ("R12-developer-holding", "Developer holding", "Developer wallet holds at most 5%, when reported."),
    ("R13-gt-score", "GT score", "GeckoTerminal score at least 40, when reported."),
]

CSS = """
:root{--ink:#16181d;--mut:#5c6270;--line:#e3e5ea;--bg:#fbfbf9;--card:#fff;
--acc:#0c6b3f;--bad:#a33b2e;--mono:ui-monospace,'SF Mono',Menlo,Consolas,monospace}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);
font:16px/1.55 -apple-system,'Segoe UI',Helvetica,Arial,sans-serif}
.wrap{max-width:880px;margin:0 auto;padding:40px 20px 72px}
header{border-bottom:3px solid var(--ink);padding-bottom:18px;margin-bottom:8px}
h1{font-size:34px;margin:0;letter-spacing:-.5px}
.sub{color:var(--mut);margin:6px 0 0;max-width:62ch}
.stats{display:flex;gap:0;border:1px solid var(--line);background:var(--card);
margin:22px 0;flex-wrap:wrap}
.stat{flex:1 1 120px;padding:14px 16px;border-right:1px solid var(--line)}
.stat:last-child{border-right:0}
.stat b{display:block;font:600 24px var(--mono)}
.stat span{color:var(--mut);font-size:12.5px;text-transform:uppercase;letter-spacing:.06em}
h2{font-size:20px;margin:36px 0 6px}
.note{color:var(--mut);font-size:14px;margin:0 0 14px}
table{width:100%;border-collapse:collapse;background:var(--card);
border:1px solid var(--line);font-size:14px}
th,td{padding:8px 10px;border-bottom:1px solid var(--line);text-align:left;
vertical-align:top}
th{font-size:12px;text-transform:uppercase;letter-spacing:.06em;color:var(--mut)}
td.num,th.num{text-align:right;font-family:var(--mono);white-space:nowrap}
.pass{color:var(--acc);font-weight:600}.rej{color:var(--bad)}
.mono{font-family:var(--mono);font-size:12.5px;word-break:break-all}
.brief{background:var(--card);border:1px solid var(--line);border-left:4px solid var(--acc);
padding:6px 20px 14px;margin:14px 0}
.brief h3{margin:14px 0 6px;font-size:18px}
.brief ul{margin:6px 0;padding-left:20px}
.brief li{margin:3px 0}
.brief blockquote{margin:10px 0;color:var(--mut);border-left:3px solid var(--line);
padding-left:12px;font-size:14px}
footer{margin-top:48px;border-top:1px solid var(--line);padding-top:14px;
color:var(--mut);font-size:13.5px}
a{color:var(--acc)}
@media(max-width:640px){.stat{flex:1 1 40%}}
"""


def esc(text):
    return html.escape(str(text if text is not None else "—"))


def md_to_html(md):
    """Tiny renderer for the briefing markdown poolscout.py emits."""
    out, in_list = [], False
    for line in md.splitlines():
        if line.startswith("## "):
            if in_list:
                out.append("</ul>"); in_list = False
            out.append(f"<h3>{esc(line[3:])}</h3>")
        elif line.startswith("- "):
            if not in_list:
                out.append("<ul>"); in_list = True
            text = esc(line[2:])
            text = re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)",
                          r'<a href="\2">\1</a>', text)
            text = text.replace("`", "")
            out.append(f"<li>{text}</li>")
        elif line.startswith("> "):
            if in_list:
                out.append("</ul>"); in_list = False
            out.append(f"<blockquote>{esc(line[2:])}</blockquote>")
        elif line.strip() and not line.startswith("#"):
            if in_list:
                out.append("</ul>"); in_list = False
            out.append(f"<p>{esc(line).replace('_', '').replace('`', '')}</p>")
    if in_list:
        out.append("</ul>")
    return "\n".join(out)


def build_site(root: Path):
    data_dir, docs = root / "data", root / "docs"
    docs.mkdir(exist_ok=True)
    db = sqlite3.connect(data_dir / "poolscout.db")
    runs = db.execute(
        "SELECT run_id, started_at, scanned, rejected, passed, api_calls "
        "FROM runs ORDER BY run_id").fetchall()
    latest = runs[-1][0] if runs else None
    decisions = []
    if latest:
        decisions = [json.loads(r[0]) for r in db.execute(
            "SELECT snapshot FROM decisions WHERE run_id=?", (latest,))]
    total_decisions = db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0]
    total_pass = db.execute(
        "SELECT COUNT(*) FROM decisions WHERE verdict='pass'").fetchone()[0]
    db.close()

    briefings = []
    brief_dir = data_dir / "briefings"
    if brief_dir.exists():
        for path in sorted(brief_dir.glob("*.md"), reverse=True)[:3]:
            text = path.read_text()
            body = text.split("\n", 2)[-1] if text.startswith("#") else text
            briefings.append((path.stem, body))

    reason_counts = Counter()
    for d in decisions:
        for reason in d["reasons"]:
            reason_counts[reason.split(":")[0]] += 1

    passed = sorted([d for d in decisions if d["verdict"] == "pass"],
                    key=lambda d: -(d["score"] or 0))
    rejected = [d for d in decisions if d["verdict"] == "reject"]

    (docs / "data.json").write_text(json.dumps({
        "generated_from_run": latest,
        "runs": [dict(zip(
            ["run_id", "started_at", "scanned", "rejected", "passed", "api_calls"], r))
            for r in runs],
        "latest_decisions": decisions,
        "attribution": "Data by CoinGecko",
    }, indent=1))

    parts = [f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>PoolScout — autonomous new-pool scout for Solana</title>
<style>{CSS}</style></head><body><div class="wrap">
<header><h1>PoolScout</h1>
<p class="sub">An autonomous agent that screens newly created Solana liquidity
pools against 13 hard rules, logs every rejection with its reason, and writes
a briefing for the survivors in which every number cites the CoinGecko API
response it came from. It runs on a timer, unattended. It never trades.</p>
</header>
<div class="stats">
<div class="stat"><b>{len(runs)}</b><span>scan runs</span></div>
<div class="stat"><b>{total_decisions}</b><span>pools judged</span></div>
<div class="stat"><b>{total_pass}</b><span>passed all rules</span></div>
<div class="stat"><b>{esc(latest or '—')}</b><span>latest run (UTC)</span></div>
</div>"""]

    parts.append("<h2>Latest briefings</h2>")
    if briefings:
        for run_id, body in briefings:
            parts.append(f'<p class="note">Run {esc(run_id)} (UTC)</p>')
            for chunk in body.split("\n## "):
                chunk = chunk.strip()
                if chunk:
                    if not chunk.startswith("## "):
                        chunk = "## " + chunk
                    parts.append(f'<div class="brief">{md_to_html(chunk)}</div>')
    else:
        parts.append('<p class="note">No pool has passed all 13 rules yet. '
                     'That is the filter working, not a bug — see the rejection log below.</p>')

    parts.append(f"<h2>Latest scan — {esc(latest or '')}</h2>")
    parts.append(f'<p class="note">{len(decisions)} pools judged: '
                 f'{len(passed)} passed, {len(rejected)} rejected. '
                 'Full machine-readable log: <a href="data.json">data.json</a>.</p>')
    if reason_counts:
        parts.append("<table><tr><th>Rejection rule</th><th class=num>Pools</th></tr>")
        for rule, count in reason_counts.most_common():
            parts.append(f"<tr><td>{esc(rule)}</td><td class=num>{count}</td></tr>")
        parts.append("</table>")

    if passed:
        parts.append("<h2>Passed this run</h2><table><tr><th>Token</th><th>DEX</th>"
                     "<th class=num>Reserve</th><th class=num>Age</th><th class=num>Score</th></tr>")
        for d in passed:
            parts.append(
                f"<tr><td>{esc(d['base_symbol'])}</td><td>{esc(d['dex'])}</td>"
                f"<td class=num>${d['reserve_in_usd']:,.0f}</td>"
                f"<td class=num>{d['age_minutes']/60:.1f}h</td>"
                f"<td class=num>{d['score']}</td></tr>")
        parts.append("</table>")

    parts.append("<h2>Rejected this run (sample)</h2>"
                 '<p class="note">First 25 rejections with the exact rule and value '
                 'that fired. The complete log is in data.json and in the repo.</p>')
    parts.append("<table><tr><th>Token</th><th class=num>Reserve</th><th>Why it was rejected</th></tr>")
    for d in rejected[:25]:
        reserve = f"${d['reserve_in_usd']:,.0f}" if d["reserve_in_usd"] else "—"
        parts.append(
            f"<tr><td>{esc(d['base_symbol'] or d['pool_address'][:8])}</td>"
            f"<td class=num>{reserve}</td>"
            f"<td>{esc('; '.join(d['reasons']))}</td></tr>")
    parts.append("</table>")

    parts.append("<h2>Run history</h2><table><tr><th>Run (UTC)</th><th class=num>Scanned</th>"
                 "<th class=num>Rejected</th><th class=num>Passed</th><th class=num>API calls</th></tr>")
    for r in reversed(runs[-20:]):
        parts.append(f"<tr><td class=mono>{esc(r[0])}</td><td class=num>{r[2]}</td>"
                     f"<td class=num>{r[3]}</td><td class=num>{r[4]}</td>"
                     f"<td class=num>{r[5]}</td></tr>")
    parts.append("</table>")

    parts.append("<h2>The 13 rules</h2><table><tr><th>Rule</th><th>What it checks</th></tr>")
    for code, name, text in RULE_TEXT:
        parts.append(f"<tr><td><b>{esc(code)}</b> {esc(name)}</td><td>{esc(text)}</td></tr>")
    parts.append("</table>")

    parts.append("""<footer>
<p>Data by <a href="https://www.coingecko.com">CoinGecko</a> — onchain
megafilter, trending pools, and token info endpoints. PoolScout is a
screening log, not financial advice. Source:
<a href="https://github.com/ava-works/poolscout">github.com/ava-works/poolscout</a>.</p>
</footer></div></body></html>""")

    (docs / "index.html").write_text("\n".join(parts))
    (docs / ".nojekyll").write_text("")
