# PoolScout

An autonomous new-pool scout for Solana. Every 30 minutes, unattended,
PoolScout scans newly created Solana liquidity pools through the CoinGecko
API, screens each one against 13 hard rules, logs every rejection with the
exact rule and value that fired, and writes a briefing for the survivors in
which every number cites the API response it came from.

**Live dashboard:** https://ava-works.github.io/poolscout/

It never trades, never holds a wallet key, and never invents a number. When
the API does not report a field, the briefing says "not reported". The git
history of `docs/` and `data/` is the agent's public run history — each scan
commits its own decision log.

![Dashboard](screenshots/dashboard.png)
![Briefing](screenshots/briefing.png)
![Rejection log](screenshots/rejections.png)

## Why

Roughly 20 new Solana pools are created every minute, most of them dust:
median reserve around $1,000, many with live mint authority or a handful of
holders controlling supply. A human cannot read that firehose, and a
chatbot summarizing it will happily hallucinate figures. PoolScout is the
boring alternative: fixed rules, applied the same way every run, with a
written reason for every "no" and a cited source for every "yes".

## How it works

Each scan pulls three views of new Solana pools from CoinGecko, dedupes by
pool address, then applies the rules in two stages. Pool-level rules run
first (cheap); only survivors cost a token-info call.

| Rule | Check |
| --- | --- |
| R1-liquidity | Reserve ≥ $15,000 |
| R2-age | Pool age 30 min – 72 h |
| R3-activity | ≥ 20 transactions and ≥ 10 unique traders in the last hour |
| R4-sell-pressure | Sells ≤ 65% of last hour's transactions |
| R5-volume | 24h volume ≥ $5,000 and ≤ 50× reserve (wash-trade guard) |
| R6-price-move | Last hour's price change within ±150% |
| R7-mint-authority | Must be renounced |
| R8-freeze-authority | Must be renounced |
| R9-honeypot | Not flagged as a honeypot |
| R10-concentration | Top 10 holders ≤ 40% of supply |
| R11-holders | ≥ 100 holders |
| R12-developer-holding | Developer ≤ 5%, when reported |
| R13-gt-score | GeckoTerminal score ≥ 40, when reported |

Survivors get a transparent 0–100 score (liquidity 30, holders 25, GT score
25, buy share 20) with the breakdown printed in the briefing. The score
ranks; it never overrides a rule.

## Run it yourself

Python 3.10+, standard library only — nothing to install.

```bash
cp .env.example .env        # then put your CoinGecko API key in it
export $(cat .env)          # or: export COINGECKO_API_KEY=...
python3 poolscout.py scan   # one scan: log decisions, write briefings, rebuild dashboard
python3 poolscout.py status # run history summary
```

To run it unattended every 30 minutes, use the included systemd units
(`deploy/poolscout.service`, `deploy/poolscout.timer`) or any cron:

```cron
*/30 * * * * cd /path/to/poolscout && COINGECKO_API_KEY=... python3 poolscout.py scan
```

`deploy/publish.sh` additionally commits and pushes the regenerated
dashboard and decision log after each run, which is how the live site stays
current.

## How CoinGecko API is used

CoinGecko data is the product's only input and drives every decision:

- `GET /onchain/pools/megafilter?networks=solana&sort=pool_created_at_desc&reserve_in_usd_min=3000`
  — newest pools that already hold some liquidity (3 pages per run).
- `GET /onchain/pools/megafilter?networks=solana&sort=h24_volume_usd_desc&reserve_in_usd_min=20000`
  — young pools the market is actually trading (age filtered locally).
- `GET /onchain/networks/solana/trending_pools` — where attention is flowing.
- `GET /onchain/networks/solana/tokens/{address}/info` — mint/freeze
  authority, honeypot flag, holder count and distribution, developer
  holding, GT score. Called only for pools that pass the pool-level rules.

Every figure in a briefing names the endpoint it came from. Data is
attributed to CoinGecko on the dashboard and in every briefing.

## How Solana is used

PoolScout watches Solana specifically: every pool, token, mint/freeze
authority and holder figure above is Solana onchain data (network id
`solana`), and each briefing links the pool on GeckoTerminal for onchain
verification. The agent is read-only by design — no wallet, no signing, no
transactions — because its job is trustworthy screening, and a screening
log that cannot move funds cannot be bribed by its own positions.

## Layout

- `poolscout.py` — the agent (scan, rules, briefings, storage)
- `dashboard.py` — regenerates `docs/index.html` + `docs/data.json`
- `data/decisions.jsonl`, `data/runs.jsonl` — append-only decision log
- `data/briefings/` — one markdown briefing file per run with survivors
- `docs/` — GitHub Pages dashboard
- `deploy/` — systemd units + publish script

Built during the CoinGecko Long Tail hackathon (from 1 Dec 2026) for the
AI Agents track. Screening only — not financial advice. Data by CoinGecko.
