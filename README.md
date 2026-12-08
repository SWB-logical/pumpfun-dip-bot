[![make.fun](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/swb-logical/pumpfun-dip-bot/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/swb-logical/pumpfun-dip-bot/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)

# Pump.fun Dip Bot — Pump.fun 6H Paper Bot Sprint

A deterministic paper-trading bot for make.fun's `pumpfun-replay` template
(`pumpfun-forward-6h`, ranked by net PnL). It trades 10 SOL of paper money
on a 6-hour pump.fun replay. Paper money only — no real funds are traded.

> **Note:** before submitting, replace `swb-logical` / `pumpfun-dip-bot` in
> the rank/reward badge URLs above with this repository's actual GitHub
> owner and name, and set the repo's GitHub About website to make.fun with
> the topic `makefun`.

## Strategy

Two legs, both pure functions of the batches the harness sends (no clock,
no randomness, no network, no I/O):

1. **Strong mean reversion (the money leg).** A bonding curve that ran up
   and then dropped 30–45% from its recent high (2500-slot window), while
   buyers are still stepping in (≥3 buys in the last 6 trades, the most
   recent trade a buy, net flow ≥ 0), tends to bounce part of the way back.
   Only the strongest curves are bought — real SOL reserves ≥ 50 SOL —
   in 0.10 SOL tranches (max 0.20 SOL per position). A position is sold
   whole on a +15% take profit, a −10% stop loss, or after 200 slots held,
   then the coin cools down for 300 slots.
2. **Guardrail probes (the safety leg).** The competition requires a round
   trip of at least 0.01 SOL on each of at least 20 coins. While fewer than
   30 distinct coins have been traded, the bot also opens tiny 0.012 SOL
   probe round trips on liquid curves (real SOL ≥ 3) and sells them whole
   on the next batch. A probe costs ~0.0006 SOL in fees.

Buys use 500 bps slippage, sells 3000 bps. Sizing respects the harness
caps (max 5 open positions, max 16 orders per batch, buys capped at 1%
of a curve's real SOL reserve).

## How it was chosen

The kit's pilot strategies were all backtested on the dev window with the
kit's own simulator: momentum −9.39 SOL, plain mean reversion −4.02 SOL,
launch sniper −0.49 SOL. Restricting mean reversion to strong curves
(≥30 SOL real reserves) with small tranches flipped it positive, and the
probe leg was added only to guarantee the 20-coin guardrail on unseen
final data. A revision pass then swept the strength bar on the same dev
window (30 → +0.089 SOL, 40 → +0.223, 50 → +0.318, 60 → +0.034): 50 SOL
is the peak of a clean curve, so the bar was raised to 50 SOL.

## Local grade (dev window, `grade-local --driver process`)

- Net PnL: **+0.318 SOL** (+3.18% on 10 SOL), max drawdown 0.0069
- Fills 130, round trips 48, distinct coins 38, win rate 29%
- 90% bootstrap interval −0.41 … +0.62 SOL was measured on the earlier
  30-SOL version — the dev edge is small and coin-concentrated, so the
  final window is a genuine coin flip: this bot is a disciplined,
  fee-aware entry, not a guaranteed win.

## Layout

- `main.py` — the bot (entrypoint, Python 3.13, stdlib only)
- `vendor/makefun_bot.py` — the kit's Python protocol shim, vendored
  byte-for-byte from `sdk/python/makefun_bot.py`
- `.makefun/owner.json` — claim file naming the payout wallet
- `LICENSE` — MIT

## Run it locally

```sh
node <kit>/cli/makefun.mjs grade-local --kit <kit> --bot . --driver process
```
