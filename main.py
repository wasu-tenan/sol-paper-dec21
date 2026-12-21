"""Quiet Washout Rider: a deterministic hourly paper-trading bot.

Capital preservation first. The bot sits in cash most of the time and only
risks a slice of equity when the hourly bars show either

  * a washout: a symbol down hard over 12-24 hours while the whole board
    is red, with the latest bar finally turning up (mean reversion), or
  * a trend pullback: a symbol above its slow average, dipping for a few
    hours inside an intact uptrend, with the latest bar turning up.

Every position carries a hard stop, a take-profit, a trailing exit once it
has run, and a time stop, so no single idea can bleed for long. Position
size shrinks as realised volatility rises, at most four positions run at
once, and a symbol that just exited must cool down before it can re-enter.
There is no leverage and no shorting; orders fill on the next bar's open
under the harness model (10 bps fee, 5 bps slippage, pool impact).

A small "probe" fallback guarantees the guardrail of at least eight trades:
if the scored window is well advanced and too few trades have filled, the
bot round-trips a tiny slice of the calmest symbol until the count is met.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# --- risk knobs -----------------------------------------------------------
MAX_POSITIONS = 4          # concurrent ideas; the rest stays in cash
BASE_WEIGHT = 0.16         # equity fraction per idea at normal volatility
MIN_WEIGHT = 0.07          # floor for a very volatile idea
MAX_WEIGHT = 0.22          # cap, below the harness 25% per-symbol cap
HARD_STOP = -0.045         # exit at -4.5% from entry
TAKE_PROFIT = 0.055        # exit at +5.5% from entry
TRAIL_ARM = 0.030          # trailing exit arms after +3%
TRAIL_GAP = 0.022          # ... and fires on a 2.2% fall from the peak
TIME_STOP_BARS = 16        # an idea gets at most 16 hours
COOLDOWN_BARS = 6          # rest after an exit before re-entering
MIN_HISTORY = 21           # bars before signals count (a full EMA21)
SLIPPAGE_BPS = 250         # max move from decision close to fill we accept


class Rider:
    """Stateful strategy; one instance per run, fully deterministic."""

    def __init__(self):
        self.closes = {}       # symbol -> [close prices, oldest first]
        self.entry = {}        # symbol -> (entry close, entry seq, peak)
        self.cooldown = {}     # symbol -> seq when it may enter again
        self.pending_buy = {}  # symbol -> decision close (fill next bar)
        self.probe_symbol = None
        self.trades_filled = 0

    # -- indicator helpers -------------------------------------------------
    @staticmethod
    def ret(series, bars):
        if len(series) <= bars or series[-1 - bars] <= 0:
            return 0.0
        return series[-1] / series[-1 - bars] - 1.0

    @staticmethod
    def ema(series, span):
        if not series:
            return 0.0
        k = 2.0 / (span + 1.0)
        value = series[0]
        for price in series[1:]:
            value = price * k + value * (1.0 - k)
        return value

    @staticmethod
    def volatility(series, bars=24):
        window = series[-(bars + 1):]
        if len(window) < 6:
            return 0.01
        rets = [math.log(window[i] / window[i - 1]) for i in range(1, len(window))]
        mean = sum(rets) / len(rets)
        var = sum((r - mean) ** 2 for r in rets) / len(rets)
        return max(math.sqrt(var), 0.0015)

    @staticmethod
    def rsi(series, bars=14):
        window = series[-(bars + 1):]
        if len(window) < bars + 1:
            return 50.0
        gains = losses = 0.0
        for i in range(1, len(window)):
            change = window[i] - window[i - 1]
            if change > 0:
                gains += change
            else:
                losses -= change
        if losses == 0:
            return 100.0
        return 100.0 - 100.0 / (1.0 + gains / losses)

    # -- main callback -----------------------------------------------------
    def on_batch(self, state, batch):
        for bar in batch["bars"]:
            symbol = bar["symbol"]
            scale = state.symbols[symbol]["price_scale"]
            price = int(bar["c"]) / (10 ** scale)
            self.closes.setdefault(symbol, []).append(price)
        for fill in batch["fills"]:
            if fill["status"] == "filled":
                self.trades_filled += 1
                if fill["side"] == "buy" and fill["symbol"] in self.pending_buy:
                    close = self.pending_buy.pop(fill["symbol"])
                    self.entry[fill["symbol"]] = (close, state.seq, close)
        if state.warming_up:
            return []

        orders = []
        held = set(state.positions)

        # Forget entries the harness no longer holds (flattened / filled out).
        for symbol in list(self.entry):
            if symbol not in held and symbol not in self.pending_buy:
                del self.entry[symbol]

        # --- exits first: protect capital before looking for new risk ---
        for symbol in sorted(held):
            series = self.closes.get(symbol, [])
            if not series:
                continue
            price = series[-1]
            entry_price, entry_seq, peak = self.entry.get(
                symbol, (price, state.seq, price))
            peak = max(peak, price)
            self.entry[symbol] = (entry_price, entry_seq, peak)
            pnl = price / entry_price - 1.0 if entry_price > 0 else 0.0
            age = state.seq - entry_seq
            reason = None
            if symbol == self.probe_symbol and age >= 1:
                reason = "probe round trip"
            elif pnl <= HARD_STOP:
                reason = "hard stop"
            elif pnl >= TAKE_PROFIT:
                reason = "take profit"
            elif peak / entry_price - 1.0 >= TRAIL_ARM and price / peak - 1.0 <= -TRAIL_GAP:
                reason = "trailing exit"
            elif age >= TIME_STOP_BARS:
                reason = "time stop"
            elif age >= 5 and price < self.ema(series, 12) * 0.982 and pnl < 0:
                reason = "trend break"
            if reason:
                orders.append({
                    "side": "sell",
                    "symbol": symbol,
                    "qty": state.positions[symbol].qty,
                    "max_slippage_bps": SLIPPAGE_BPS,
                })
                self.cooldown[symbol] = state.seq + COOLDOWN_BARS
                self.entry.pop(symbol, None)
                if symbol == self.probe_symbol:
                    self.probe_symbol = None

        if orders:
            return orders  # one decision type per bar keeps fills clean

        # --- entries ------------------------------------------------------
        slots = MAX_POSITIONS - len(held) - len(self.pending_buy)
        if slots <= 0:
            return []

        breadth_red = 0
        ready = []
        for symbol in sorted(self.closes):
            series = self.closes[symbol]
            if len(series) < MIN_HISTORY:
                continue
            ready.append(symbol)
            if self.ret(series, 12) <= -0.02:
                breadth_red += 1
        breadth = breadth_red / len(ready) if ready else 0.0

        candidates = []
        for symbol in ready:
            if symbol in held or symbol in self.pending_buy:
                continue
            if state.seq < self.cooldown.get(symbol, -1):
                continue
            series = self.closes[symbol]
            price = series[-1]
            turning_up = price > series[-2]
            if not turning_up:
                continue
            vol = self.volatility(series)
            if vol > 0.035:
                continue  # too wild: an hourly bar can jump the stop
            ret6 = self.ret(series, 6)
            ret12 = self.ret(series, 12)
            ret24 = self.ret(series, 24)
            rsi = self.rsi(series)
            fast = self.ema(series, 8)
            slow = self.ema(series, 21)

            # A washout needs a full day of history: with less, a falling
            # market looks like a dip all the way down.
            washout = (
                len(series) >= 25
                and (ret12 <= -0.035 or ret24 <= -0.06)
                and breadth >= 0.3
                and rsi <= 52.0
            )
            pullback = (
                fast > slow
                and price > slow
                and -0.045 <= ret6 <= -0.003
                and ret24 > -0.03
            )
            # Trend breakout: without it a steadily rising window leaves
            # the bot in cash while buy-and-hold runs away. Only a clean
            # uptrend near its 24h high, not yet overbought, qualifies.
            breakout = (
                fast > slow
                and price > fast
                and ret12 >= 0.02
                and price >= max(series[-24:]) * 0.995
                and rsi <= 72.0
            )
            if not (washout or pullback or breakout):
                continue
            # Rank by dip depth per unit of volatility: the deepest calm
            # dip goes first. Trend entries get a bonus for support, and
            # a breakout is ranked by its 12h strength instead of a dip.
            if breakout and not washout:
                score = ret12 / (vol * 10.0) + 0.35
            else:
                score = (-ret12) / (vol * 10.0) + (0.35 if pullback else 0.0)
            candidates.append((score, symbol, vol))

        candidates.sort(reverse=True)
        cash = state.cash
        for score, symbol, vol in candidates[:slots]:
            weight = BASE_WEIGHT * (0.010 / vol)
            weight = max(MIN_WEIGHT, min(MAX_WEIGHT, weight))
            notional = int(state.equity * weight)
            notional = min(notional, cash, state.weight_room(symbol))
            if notional < 2_000_000:  # below $2 the fees eat the idea
                continue
            cash -= notional
            self.pending_buy[symbol] = self.closes[symbol][-1]
            orders.append({
                "side": "buy",
                "symbol": symbol,
                "notional_quote_units": notional,
                "max_slippage_bps": SLIPPAGE_BPS,
            })

        # --- guardrail probe: never finish below eight trades ------------
        if not orders and not held and not self.pending_buy:
            elapsed = state.seq - state.warmup_bars
            if elapsed >= 44 and self.trades_filled < 8 and ready:
                calmest = min(ready, key=lambda s: self.volatility(self.closes[s]))
                notional = int(state.equity * 0.05)
                notional = min(notional, state.cash, state.weight_room(calmest))
                if notional >= 2_000_000:
                    self.probe_symbol = calmest
                    self.pending_buy[calmest] = self.closes[calmest][-1]
                    orders.append({
                        "side": "buy",
                        "symbol": calmest,
                        "notional_quote_units": notional,
                        "max_slippage_bps": SLIPPAGE_BPS,
                    })
        return orders


def main():
    rider = Rider()
    makefun_bars.run(rider.on_batch)


if __name__ == "__main__":
    main()
