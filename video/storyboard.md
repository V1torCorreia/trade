# Explainer video: script and storyboard

- **Length:** 1:37, 16:9, 1920×1080, 30 fps
- **Audience:** developers who land on the GitHub repo
- **One idea to remember:** the AI gives an opinion, plain code decides what to do with it
- **Look:** the dashboard's own light theme, system sans font, blue `#2a78d6` and orange `#eb6834` on `#f9f9f7`
- **Subtitles:** always on, since many people watch muted

## Storyboard

### 1. The hook (0:00–0:09)

> What if a whole firm of AI agents ran a stock portfolio? Analysts, researchers, a trader, a risk team. This project tries it.

**Picture:** an empty desk grid. Seven labelled seats light up one by one, using the dashboard's stage names.
**On screen:** `trade`

### 2. What it is (0:09–0:22)

> The agents come from TradingAgents, an open-source project by Tauric Research. This repo connects them to Alpaca, a brokerage, through a paper account: real market prices, simulated money.

**Picture:** two blocks, "TradingAgents" on the left and "Alpaca paper account" on the right. The `bridge/` block slides in and joins them. Arrows show both directions: cash and positions come in from Alpaca, orders go back out.
**On screen:** "Original project: github.com/TauricResearch/TradingAgents" under the left block, and a "PAPER ACCOUNT" badge that stays in the corner until the end

### 3. Choosing the stocks (0:22–0:37)

> Every trading day, it starts with big mainstream names, like Nvidia, Apple and Microsoft. If other stocks are trending, a scout adds up to three. Those, plus anything it already owns, all get a full analysis.

**Picture:** five chips are already in place: NVDA, AAPL, MSFT, AMZN, GOOGL. Up to three "trending" chips drop in beside them, then the open positions. All of them come together into one list.
**On screen:** the headings "Mainstream", "Trending" and "Already owned", then "14 stocks that day, all analysed". Tickers as text, no company logos

### 4. The analysis (0:37–0:53)

> Four analysts study each stock: price action, sentiment, news and fundamentals. A bull and a bear argue the case. A trader makes a proposal, the risk team challenges it, and a portfolio manager gives one rating, from Buy to Sell.

**Picture:** one ticker travels through the pipeline. Four cards fill in together, then split into two facing speech bubbles, then narrow to a single rating.
**On screen:** one real line from each side of a debate, then the scale Buy / Overweight / Hold / Underweight / Sell

### 5. The rules (0:53–1:09)

> But the AI never sizes or sends an order. Plain, tested code does. A buy can take a stock to five percent of the account, and the portfolio to sixty. No clear rating? No order. Approved orders go to the Alpaca paper account.

**Picture:** the rating hits a gate marked `sizing.py`. Two gauges fill and stop at 5% and 60%. A "REVIEW" chip arrives and is turned away. The approved orders travel on to the "Alpaca paper account" block from scene 2.
**On screen:** "Opinion: AI" on the left of the gate, "Decision: code" on the right

### 6. The dashboard (1:09–1:23)

> A live dashboard shows who is working, what they said, every signal and every order. It also compares the portfolio with the S&P 500 at the same exposure, so holding more cash doesn't pass for skill.

**Picture:** the real dashboard: the run of 23 December, then the signals grid, then the "Portfolio vs SPY" chart.
**On screen:** under the chart, "Paper account with a few weeks of history. This is not a track record."

### 7. The close (1:23–1:37)

> It's an experiment, not financial advice. Both repos are on GitHub: this one, and the original TradingAgents. Run it on paper, and tell me what breaks.

**Picture:** the full pipeline in one frame, then both repo addresses, one above the other.
**On screen:** `github.com/V1torCorreia/trade`, "Built on `github.com/TauricResearch/TradingAgents`", and "Research project. Alpaca paper account only. Not financial advice."

## Dashboard pictures

`capture.mjs` takes them from the real dashboard: the run, the signals by day and the portfolio against SPY.
It leaves out the account summary, the positions and the orders, which show dollar amounts, and the address bar.

## Rules for the edit

- Quote only lines that exist in `runs/<date>/reports/<TICKER>/2_research/`. Don't write debate lines for the agents.
- Don't present the gains as proof that it works. The account is paper and the history is short.
- Keep the TradingAgents credit on screen for at least 3 seconds, in scenes 2 and 7. The agents are their work.
- Put both repo links in the video description. Names as text, no company logos, and nothing that suggests Tauric Research or Alpaca endorse the project.

## Where each claim comes from

| Claim | Source |
|---|---|
| Agents by Tauric Research | [TauricResearch/TradingAgents](https://github.com/TauricResearch/TradingAgents), Apache 2.0, v0.7.1 |
| Alpaca paper account only | `bridge/broker.py`: `paper=True` is fixed in the code |
| Every trading day | `deploy/install.sh`: Mon–Fri 21:45 Lisbon time, skips US market holidays |
| Mainstream names by default | `watchlist` in `config.toml`: NVDA, AAPL, MSFT, AMZN, GOOGL |
| Up to three trending stocks, plus everything already owned | `[scout] top_n = 3` in `config.toml`, and `README.md` |
| 5% per stock, 60% in total | `[risk]` in `config.toml`. These limit buys: a stock that rises can end up above 5% |
| No clear rating, no order | `bridge/sizing.py`: REVIEW and ERROR give no order |
| Tested code | `tests/test_sizing.py` |
| S&P 500 at the same exposure | `bridge/benchmark.py` |

If `config.toml` changes, update scenes 3 and 5.
