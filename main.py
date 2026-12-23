#!/usr/bin/env python3
"""Solana 1H Bar Paper Sprint (Dec 23) - deterministic paper-trading bot.

Strategy, in plain terms
------------------------
Hourly Solana-ecosystem bars over a short final window reward patience:
most of the time this bot holds cash. It only buys a symbol after that
symbol has fallen at least 6.5% over the trailing 24 hourly closes - a
deep, day-long washout rather than ordinary noise - and it ranks such
washouts by depth, taking at most four positions of roughly a quarter
of equity each. Round-trip costs here are on the order of 30+ bps once
fees, modelled slippage and pool impact are counted, so the exit rules
aim at moves several times that size: take profit at +3%, stop out at
-3%, and once a position has been up 2% a 2% trailing stop protects
the gain. Positions are also closed after 24 bars so capital cannot sit
in a stale idea, and a symbol that was just sold rests for 6 bars
before it can be bought again.

One late-window safeguard keeps the entry nearer the guardrails (at
least 8 trades) without trading for its own sake early: if fewer than
four entries have been made by bar 62, the washout threshold relaxes
from 6.5% to 5%. In the development window it never fires.

Determinism: no clock, no randomness, no network, no files. The same
bars always produce the same orders, byte for byte.
"""

import json
import sys

# --- strategy constants -------------------------------------------------
LOOKBACK = 24            # bars for the washout measurement
WASHOUT = 0.065          # buy after a >=6.5% fall over LOOKBACK bars
RELAX_FROM = 62          # bar from which the threshold may relax
RELAXED_WASHOUT = 0.05   # relaxed threshold when entries are scarce
MIN_ENTRIES = 4          # entries the late safeguard tries to reach
TAKE_PROFIT = 0.03
STOP_LOSS = 0.03
TRAIL_ARM = 0.02         # trailing stop arms after +2%
TRAIL_GAP = 0.02         # ... and exits 2% below the peak close
MAX_HOLD_BARS = 24
MAX_POSITIONS = 4
POSITION_FRACTION = 0.24     # of equity, under the 25% weight cap
COOLDOWN_BARS = 6        # rest after a sale before re-entry
MAX_SLIPPAGE_BPS = 1000      # gate only; modelled costs apply regardless
MIN_NOTIONAL = 1_000_000     # 1 USDC in micro units


class Bot:
    def __init__(self, hello):
        self.symbols = {s["symbol"]: s for s in hello["symbols"]}
        self.quote_scale = hello["capital"]["quote_scale"]
        self.warmup_bars = hello.get("warmup_bars", 0)
        self.closes = {name: [] for name in self.symbols}
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.positions = {}       # symbol -> {"qty": int, "cost": int}
        self.entry_bar = {}       # symbol -> seq when first seen held
        self.peak_close = {}      # symbol -> highest close since entry
        self.entries_made = 0
        self.last_exit = {}
        self.order_seq = 0

    # -- helpers ---------------------------------------------------------
    def price(self, symbol, raw):
        return int(raw) / 10 ** self.symbols[symbol]["price_scale"]

    def position_value(self, symbol):
        """Current value of a held position in quote micro units."""
        held = self.positions.get(symbol)
        if not held or not self.closes[symbol]:
            return 0
        info = self.symbols[symbol]
        raw_close = self.raw_close[symbol]
        return (held["qty"] * raw_close * 10 ** self.quote_scale
                // 10 ** (info["qty_scale"] + info["price_scale"]))

    def next_id(self):
        self.order_seq += 1
        return "o%d" % self.order_seq

    def buy_order(self, symbol, notional):
        return {"side": "buy", "client_id": self.next_id(),
                "symbol": symbol,
                "notional_quote_units": str(int(notional)),
                "max_slippage_bps": MAX_SLIPPAGE_BPS}

    def sell_order(self, symbol):
        return {"side": "sell", "client_id": self.next_id(),
                "symbol": symbol,
                "qty": str(self.positions[symbol]["qty"]),
                "max_slippage_bps": MAX_SLIPPAGE_BPS}

    # -- main decision ---------------------------------------------------
    def on_batch(self, batch):
        seq = batch["seq"]
        self.raw_close = getattr(self, "raw_close", {})
        for bar in batch["bars"]:
            name = bar["symbol"]
            if name in self.symbols:
                self.closes[name].append(self.price(name, bar["c"]))
                self.raw_close[name] = int(bar["c"])
        account = batch["account"]
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        held_now = {p["symbol"]: {"qty": int(p["qty"]),
                                   "cost": int(p["cost_quote_units"])}
                    for p in account["positions"]}
        for name in held_now:
            if name not in self.positions:
                self.entry_bar[name] = seq
                self.peak_close[name] = self.closes[name][-1] \
                    if self.closes[name] else 0.0
        for name in list(self.entry_bar):
            if name not in held_now:
                self.last_exit[name] = seq
                del self.entry_bar[name]
                self.peak_close.pop(name, None)
        self.positions = held_now

        if seq < self.warmup_bars:
            return []

        orders = []
        selling = set()
        # Exits first: profit target, stop, trailing stop, stale hold.
        for name in sorted(self.positions):
            if not self.closes[name]:
                continue
            close = self.closes[name][-1]
            self.peak_close[name] = max(self.peak_close.get(name, close),
                                        close)
            cost = self.positions[name]["cost"]
            pnl = self.position_value(name) / cost - 1.0 if cost else 0.0
            peak_pnl = 0.0
            if cost and self.peak_close[name]:
                qty = self.positions[name]["qty"]
                info = self.symbols[name]
                peak_value = (qty * self.peak_close[name]
                              * 10 ** (self.quote_scale - info["qty_scale"]))
                peak_pnl = peak_value / cost - 1.0
            held_bars = seq - self.entry_bar.get(name, seq)
            trailing_hit = (peak_pnl >= TRAIL_ARM and self.peak_close[name]
                            and close / self.peak_close[name] - 1.0
                            <= -TRAIL_GAP)
            if (pnl >= TAKE_PROFIT or pnl <= -STOP_LOSS or trailing_hit
                    or held_bars >= MAX_HOLD_BARS):
                orders.append(self.sell_order(name))
                selling.add(name)

        # Entries. Sell proceeds do not fund buys in the same reply, so
        # size against the cash already in hand.
        open_after = len(self.positions) - len(selling)
        room = self.cash
        threshold = WASHOUT
        if seq >= RELAX_FROM and self.entries_made < MIN_ENTRIES:
            threshold = RELAXED_WASHOUT
        candidates = []
        for name in sorted(self.symbols):
            if name in self.positions:
                continue
            if seq - self.last_exit.get(name, -10 ** 9) < COOLDOWN_BARS:
                continue
            history = self.closes[name]
            if len(history) <= LOOKBACK:
                continue
            change = history[-1] / history[-1 - LOOKBACK] - 1.0
            if change <= -threshold:
                candidates.append((-change, name))
        candidates.sort(reverse=True)
        fraction = POSITION_FRACTION
        for _score, name in candidates:
            if open_after >= MAX_POSITIONS:
                break
            notional = int(min(fraction * self.equity, room * 0.98))
            if notional < MIN_NOTIONAL:
                break
            orders.append(self.buy_order(name, notional))
            room -= notional
            open_after += 1
            self.entries_made += 1
        return orders


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        message = json.loads(line)
        kind = message.get("type")
        if kind == "hello":
            bot = Bot(message)
        elif kind == "batch":
            orders = bot.on_batch(message)
            reply = {"type": "reply", "seq": message["seq"],
                     "orders": orders}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
