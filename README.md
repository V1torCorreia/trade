# trade

Uses [TradingAgents](https://github.com/TauricResearch/TradingAgents) (v0.7.1, commit `9fa1196`)
as an analysis "firm" and connects its decisions to an **Alpaca paper** account.
The code has no live mode.

```
watchlist ─► TradingAgents (analysts → bull/bear debate → trader → risk → portfolio manager)
          ─► rating: Buy / Overweight / Hold / Underweight / Sell
          ─► bridge/sizing.py (fixed risk rules, in code)
          ─► Alpaca paper (market orders, valid for the day)
```
![alt text](image.png)

## Installation

```bash
git clone https://github.com/TauricResearch/TradingAgents.git vendor/TradingAgents
uv venv .venv --python 3.13
uv pip install --python .venv -e vendor/TradingAgents alpaca-py pytest
cp .env.example .env   # and fill in the keys
```

## Usage

```bash
# 1. Test the Alpaca connection and the sizing without spending LLM calls
.venv/Scripts/python -m bridge.run --signals NVDA=Buy,AAPL=Hold

# 2. A cheap agent run (1 ticker, 2 analysts), without sending orders
.venv/Scripts/python -m bridge.run --tickers NVDA --analysts market,news

# 3. The full watchlist, sending the orders to the paper account
.venv/Scripts/python -m bridge.run --execute
```

Without `--tickers` or `--signals`, the day's list is **watchlist + open positions + scout picks**.
Open positions are always included, so none goes unreviewed once it leaves the watchlist or the scout.
Only one share class per company goes in (GOOG/GOOGL, BRK.A/BRK.B…, listed in `bridge/companies.py`):
the one you hold, if any. The scout also won't suggest another class of a company already on the list.

Each run writes to `runs/<date>/`: `plan.json` (signals, plan and where each ticker came from), `scout.json`,
`reports/<TICKER>/` (the agents' reports, with HTML), `transcripts/<TICKER>.txt` (every agent message)
and `executed.json` (orders sent). The live state is in `runs/live.json`.
A second `--execute` run on the same day is refused unless you pass `--force`.

### Interrupted runs

An agent run takes hours. If the process dies halfway (VM reboot, `kill`),
`runs/<date>/progress.json` keeps the day's universe and the signal of each ticker already finished:

```bash
.venv/Scripts/python -m bridge.run --resume
```

`--resume` finishes the most recent run left halfway, if it started less than 20 h ago (`--resume-max-age`).
It uses the same date, the same tickers and the same mode (with or without `--execute`). It only runs the agents on
the missing tickers and on those that ended in ERROR. If the original process is still alive, it does nothing. The
dashboard marks a run as **interrupted** when the process that was writing it no longer exists. On the VM,
`trade-resume` does this on its own 3 min after each boot.

### Scout (config.toml → `[scout]`)

Before the agents, it adds the day's `top_n` most "trending" tickers to the watchlist:

1. **Candidates** (Alpaca, free): most active by trades and by volume, top gainers/losers
   and tickers mentioned in the news (Benzinga) of the last 24 h.
2. **Filters**: tradable and fractionable on Alpaca, a stock (not an ETF), price ≥ `min_price`,
   market cap ≥ `min_market_cap_b` (yfinance).
3. **Choice**: one call to the quick model with the candidates and the headlines, which prefers those with
   a concrete catalyst. If the LLM fails, the highest scores are kept (`use_llm = false` always does this).

The result (candidates, rejected ones and why, picks and reason) goes to `runs/<date>/scout.json`.
If the scout fails, the run goes on with the watchlist only. `--no-scout` turns it off for one run.
Trending tickers are often volatile: sizing applies the same risk rules to them.

### Free models (OpenRouter)

The `:free` models change and are often limited by the provider (error 429 "Provider returned error").
Before a run, check that the ones in `.env` answer and call tools:

```bash
.venv/Scripts/python -m bridge.probe_models          # the quick/deep models from .env
.venv/Scripts/python -m bridge.probe_models --free   # every :free model with tool calling
```

Each model tested costs one call from the daily limit. Set `TRADINGAGENTS_LLM_MAX_RETRIES=10` in `.env`
so runs ride out transient 429s.

A `:free` model can also be down for hours (404 "Provider returned error"), and a 404 is not retried:
every stock ends in ERROR. That is what reserves are for, tried by OpenRouter itself within the same request:

```bash
TRADINGAGENTS_LLM_FALLBACKS=z-ai/glm-5.3:free,openrouter/free
```

Each tier's own model is dropped from the list, so the same list serves both quick and deep. `openrouter/free`
picks any free model, sometimes a small one (1-2B), so it goes last. When a reserve starts answering,
the dashboard shows a note, and another one when the `.env` model is back.

At start-up, the run checks OpenRouter's catalogue that the `.env` models (tiers and reserves) still
exist. A missing ID would make OpenRouter reject every request (400), so it leaves the run: a missing
reserve leaves the list, and a missing tier model is replaced by the first valid reserve.

In OpenRouter's log, the bot's requests show up as `TradeAgents` in the App column (headers in
`bridge/attribution.py`). To try to get the icon there too, set `OPENROUTER_APP_URL` in `.env` to the
dashboard's public URL and leave `/favicon.ico` without a password, as in `deploy/Caddyfile.example`.

### Phone alerts (ntfy)

With `NTFY_TOPIC` in `.env` (install the [ntfy](https://ntfy.sh) app and subscribe to the same topic), the run alerts when:

| When | Priority |
|---|---|
| A `.env` model no longer exists on OpenRouter | high |
| OpenRouter has scheduled a model's retirement within the next 14 days | normal |
| A reserve answered in place of a model (first time in the run) | normal |
| A stock ended in ERROR because of an LLM error (first time in the run) | high |

Catalogue alerts list the newest `:free` models that call tools, to pick the replacement from,
and open OpenRouter's list of free models when tapped. To test the topic:

```bash
.venv/Scripts/python -m bridge.ntfy "test"
```

## Dashboard

```bash
.venv/Scripts/python -m bridge.dashboard     # opens http://127.0.0.1:8787
```

Leave it open in one terminal and run `bridge.run` in another. The dashboard shows:

- **Live run**: which ticker it is on, each agent's stage (analysts → bull vs bear → trader → risk + PM),
  the tools they call, the debate lines and the final decision, refreshed every 1.5 s.
- **Account summary**: equity, cash, invested, unrealized P&L and return against SPY.
- **Portfolio vs SPY**: cumulative return over the last 3 months, with a tooltip and a table view. SPY (the
  S&P 500 ETF) also appears **at the same exposure**: each day only with the fraction of equity the portfolio had
  invested, the rest in cash (`bridge/benchmark.py`). Staying above that line shows the edge comes from the
  stocks picked and not from being more or less invested.
- **Signals by day**: a ticker × day grid. Clicking a signal opens the agents' full report.
- Alpaca **positions** and **orders**, and the **run history** with the plans, the orders sent and the transcripts.

It only listens on `127.0.0.1` and only reads data: it never sends orders.

## VM (Ubuntu)

```bash
git clone https://github.com/V1torCorreia/trade.git ~/trade && cd ~/trade
# from your PC: scp .env vm:~/trade/.env
sudo npm i -g pm2          # if you don't have it yet
bash deploy/install.sh     # idempotent: to update, git pull && bash deploy/install.sh
pm2 startup                # once, so the dashboard starts with the VM
```

`deploy/install.sh` installs the venv and TradingAgents (at the tested commit), runs the tests and creates:

- **`trade-run.timer`** (systemd): Mon-Fri at 21:45 Lisbon time it runs
  `bridge.run --execute --trading-day-only`, which exits without doing anything on US market holidays.
  To start with dry runs only: `RUN_ARGS="--trading-day-only" bash deploy/install.sh`.
  Logs: `journalctl -u trade-run -f`. Next run: `systemctl list-timers trade-run.timer`.
- **`trade-dashboard`** (pm2): the dashboard on `127.0.0.1:4055`. Logs: `pm2 logs trade-dashboard`.
  To expose it, use the block in `deploy/Caddyfile.example`, **with `basic_auth`**: the dashboard
  has no login and shows the account and the transcripts.

## Rules (config.toml → `[risk]`)

| Rating | Target position value |
|---|---|
| Buy | `max_position_pct` of equity (trims if above) |
| Overweight | at least `overweight_fraction` of the cap; never reduces |
| Hold | keeps it |
| Underweight | keeps `underweight_keep` of the position |
| Sell | closes |
| REVIEW / ERROR | no order |

Long only. Buys only use the cash above `cash_buffer_pct` (the money from the day's sells doesn't count)
and never go past `max_invested_pct` of total exposure.

## Notes

- Preferably run after the close (≈ 21:30 Lisbon time). The agents see the full day
  and the orders queue for the next open.
- Ratings are not deterministic: the same ticker on the same day can give different results.
- Before trusting the system, use the TradingAgents backtest:
  `.venv/Scripts/tradingagents backtest NVDA,AAPL --start 2026-06-01 --end 2026-10-01 --every 7`
- This is research, not financial advice.

## Tests

```bash
.venv/Scripts/python -m pytest tests
```

## License

[MIT](LICENSE). TradingAgents is a separate project by Tauric Research, under its own Apache 2.0 license.
