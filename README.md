[![make.fun · u-anhtan7d123-hourly-solana-trading-c7512e04](https://make.fun/badge/u-anhtan7d123-hourly-solana-trading-c7512e04.svg)](https://make.fun/bounty/u-anhtan7d123-hourly-solana-trading-c7512e04?utm_source=github&utm_medium=readme&utm_campaign=u-anhtan7d123-hourly-solana-trading-c7512e04)
[![rank](https://make.fun/badge/u-anhtan7d123-hourly-solana-trading-c7512e04/afox63375-maker/u-anhtan7d123-hourly-solana-trading-c7512e04/rank.svg)](https://make.fun/bounty/u-anhtan7d123-hourly-solana-trading-c7512e04/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-anhtan7d123-hourly-solana-trading-c7512e04)
[![reward](https://make.fun/badge/u-anhtan7d123-hourly-solana-trading-c7512e04/afox63375-maker/u-anhtan7d123-hourly-solana-trading-c7512e04/reward.svg)](https://make.fun/bounty/u-anhtan7d123-hourly-solana-trading-c7512e04?utm_source=github&utm_medium=readme&utm_campaign=u-anhtan7d123-hourly-solana-trading-c7512e04)

# Slackwater

A cash-first hourly trading bot for the make.fun Solana bars challenge
(FARTCOIN, JITOSOL, POPCAT, RAY, SOL, WETH, WIF), written in pure Python 3
standard library against the vendored `agent-fun/bars-replay/v1` shim in
`vendor/makefun_bars.py`.

## Strategy

Cash is the default position. The bot only spends it when the evidence is
one-sided, in two sleeves:

- **Washout sleeve.** A symbol becomes a candidate after falling at least
  2.5% below its 25-bar high with a 12-bar z-score of -0.6 or lower — and
  only on an hour that closes green while the median symbol's 3-hour return
  is no longer negative. That is capitulation plus stabilisation, rather
  than catching the knife mid-crash. A faster shock (3h <= -4% or
  6h <= -5.5%) also qualifies as a probe. Entries are 17% of equity, at most
  two new ones per bar and five open at once, with one 8% add-on tranche if
  the position falls a further 3%. Exits: take profit at +5%, trail 1.8%
  after +3% on paper, stop at -5%, and a stale exit after 26 bars unless
  the position is clearly working (hard exit at 48).
- **Core sleeve.** At a few early checkpoints (bars 2, 8, 14, 24), if the
  median symbol is already up at least 1.5% since the window opened, the bot
  buys a modest equal-weight basket (30% of equity, 37.5% if up 4%+) and
  holds it with wide stops (-10% stop, 6% trail from a +3% peak). This is
  staged participation sized by evidence: it keeps the bot in the game if
  the scored window rallies, without paying buy-and-hold's full drawdown
  when the window opens by falling.

Guardrails are handled explicitly: exposure is capped at 90% of equity,
every buy is checked against cash and the harness's per-symbol weight room,
orders per bar stay well under the cap, and if trades are scarce late in
the window the entry thresholds loosen at reduced size, with small probes
guaranteeing the 8-trade minimum. Warm-up batches (if any) are used for
history only; the index base resets to the first scored bar.

The bot is deterministic — no clock, no environment, no randomness — so two
runs produce byte-identical replies. Long-only, no leverage, sells always
use the held quantity, and `max_slippage_bps` is a sane 250.

## Backtest (honest, dev window only)

Replayed locally with the harness mechanics (next-bar-open fills, 10 bps
fee, 5 bps slippage, constant-product impact against pool depth, flatten at
the end). The dev window fell about 9-14% across symbols, so these numbers
flatter a cash-first design; the rolling and mirrored rows are there to
check the opposite regimes. Final scoring is on future prices, so none of
this is a promise.

| Scenario | Return | Buy-and-hold | Trades | Max drawdown |
| --- | ---: | ---: | ---: | ---: |
| Dev, full 136 bars | +3.6% | -8.7% | 20 | 0.8% |
| Dev, rolling 72-bar cold starts (median) | -0.6% | -3.9% (median) | 14 (median) | 2.8% (worst) |
| Dev, rolling 72-bar worst | -2.0% | — | 14+ | — |
| Price-mirrored dev (rally), full | +1.1% | +8.8% | 14 | 1.7% |
| Price-mirrored, rolling 72-bar median | +0.5% | +3.3% (median) | — | — |

It beats buy-and-hold in 71% of rolling dev windows. The known weakness is
a strong, smooth rally: a cash-first bot with a 30% core will not keep up
with a fully invested basket there. That trade is deliberate — the design
optimises for falling, flat, and moderately rising windows, where beating
buy-and-hold is actually attainable, and keeps drawdown far inside the 25%
guardrail in every scenario tested.

## Run

The grader runs `python3 -P -s main.py`; the bot speaks
`agent-fun/bars-replay/v1` on stdin/stdout via the vendored shim.
