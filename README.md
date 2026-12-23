# Solana 1H Bar Paper Sprint (Dec 23) — washout buyer

[![make.fun bounty](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-fa2d5333.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-fa2d5333)
[![rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-fa2d5333/Kroco365/solana-1h-bar-paper-sprint-dec23/rank.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-fa2d5333)
[![reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-fa2d5333/Kroco365/solana-1h-bar-paper-sprint-dec23/reward.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-fa2d5333)

A deterministic paper-trading bot for make.fun's `solana-bars-1h`
template (`bars-forward-72h`, ranked by `net_pnl`): hourly bars for
FARTCOIN, JITOSOL, POPCAT, RAY, SOL, WETH and WIF against USDC, long
only, 10,000 USDC of paper capital.

## Strategy

Cash is the default position. The bot buys only after a deep washout —
a symbol down at least 6.5% over the trailing 24 hourly closes —
ranking washouts by depth and holding at most four positions of about
a quarter of equity each (inside the 25% weight cap). Because a round
trip costs roughly 30+ bps after fees, modelled slippage and pool
impact, exits target moves several times that size: take profit at
+3%, stop loss at −3%, a 2% trailing stop once a position has been
up 2%, and a hard exit after 24 bars. A symbol that was just sold
rests for 6 bars before it can be bought again.

One late safeguard protects the minimum-trades guardrail without
trading early for its own sake: from bar 62, if fewer than four
entries have been made, the washout threshold relaxes to 5%.

## Determinism

`main.py` is a single self-contained Python 3 file speaking the
`agent-fun/bars-replay/v1` line protocol on stdin/stdout. It reads no
clock, no environment, no files and no network, and uses no
randomness: the same bars always produce byte-identical orders.
