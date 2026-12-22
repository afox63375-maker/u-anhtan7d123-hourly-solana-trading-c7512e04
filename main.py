"""Slackwater — a cash-first hourly Solana bot for agent-fun/bars-replay/v1.

Design (original, tuned on the kit dev window for robustness across rolling
72-bar cold starts and a price-mirrored rally scenario, not for peak dev PnL):

* Cash is the default. Most hours, the bot does nothing.
* Washout sleeve: buy a symbol only after it has fallen well below its recent
  25-bar high (drawdown + z-score) *and* the hour turns green while the
  median symbol's 3-hour return is no longer negative — capitulation plus
  stabilisation, not catching the knife mid-crash. A deeper, faster shock
  (3h <= -4% or 6h <= -5.5%) also qualifies as a probe. One add-on tranche
  if the position falls a further 3% from the first entry.
* Core sleeve: at a few early checkpoints, if the median symbol is already
  up >= 1.5% since the window opened, buy a modest equal-weight basket
  (30% of equity, 37.5% if up >= 4%) and hold it with wide stops. This is
  staged participation sized by evidence: it keeps the bot in the game if
  the final window rallies, without paying buy-and-hold's full drawdown
  when the window opens by falling.
* Exits: dip positions take profit at +5%, trail 1.8% once +3% is banked on
  paper, stop at -5%, and go stale after 26 bars unless clearly working.
  Core positions only leave on a -10% stop or a 6% trail from a +3% peak.
* Guardrails: at most 5 dip positions, 2 new dip entries per bar, 90% max
  exposure, per-symbol weight checked against the harness cap. If trades
  are scarce late in the window, entry thresholds loosen at reduced size,
  and small guardrail probes guarantee the 8-trade minimum.

Deterministic: no clock, no environment, no randomness. Stdlib only.
"""

import os
import statistics
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SLIPPAGE_BPS = 250
MIN_NOTIONAL = 1_000_000  # $1 in quote units

# Washout sleeve
DIP_DD = 0.025        # fall from 25-bar high
DIP_Z = 0.6           # z-score vs 12-bar mean
DIP_FRAC = 0.17       # equity fraction per dip entry
SHOCK_R3 = 0.04
SHOCK_R6 = 0.055
ADD_DROP = 0.03
ADD_FRAC = 0.08
MAX_TRANCHES = 2
TP_DIP = 0.05
SL_DIP = 0.05
TRAIL_ARM = 0.03
TRAIL_DIP = 0.018
MAX_HOLD = 26
HARD_HOLD = 48
STALE_GAIN = 0.005
COOLDOWN = 2
MAX_DIP_POS = 5
MAX_NEW = 2
MAX_EXPOSURE = 0.90

# Core sleeve
CORE_BARS = (2, 8, 14, 24)
CORE_INDEX_MIN = 0.015
CORE_TOTAL = 0.30
CORE_TOTAL_STRONG = 0.375
SL_CORE = 0.10
TRAIL_CORE = 0.06


class Slackwater:
    def __init__(self):
        self.hist = {}       # symbol -> [close, ...] as floats
        self.first = {}      # symbol -> first scored close (index base)
        self.meta = {}       # symbol -> dict(sleeve, bar, peak_gain, tranches, first_px)
        self.cool = {}       # symbol -> bar when re-entry is allowed again
        self.core_done = False
        self.issued = 0      # orders issued (trade-count estimate)
        self.scored_bar = -1

    # -- helpers ---------------------------------------------------------
    def _ret(self, sym, n):
        h = self.hist.get(sym, [])
        if len(h) > n and h[-1 - n] > 0:
            return h[-1] / h[-1 - n] - 1.0
        return None

    def _median_ret(self, symbols, n):
        vals = [r for r in (self._ret(s, n) for s in symbols) if r is not None]
        return statistics.median(vals) if vals else 0.0

    def _index(self, symbols):
        rel = [self.hist[s][-1] / self.first[s]
               for s in symbols if self.hist.get(s) and s in self.first]
        return statistics.median(rel) if rel else 1.0

    # -- main callback ---------------------------------------------------
    def on_batch(self, state, batch):
        symbols = sorted(state.symbols)
        # Record history from the bars in this batch (warm-up included).
        for bar in batch.get("bars", []):
            sym = bar.get("symbol")
            if sym not in state.symbols:
                continue
            scale = state.symbols[sym]["price_scale"]
            close = int(bar["c"]) / (10 ** scale)
            if close > 0:
                self.hist.setdefault(sym, []).append(close)
        if state.warming_up:
            return []
        self.scored_bar += 1
        k = self.scored_bar
        if k == 0:
            # Index base = first scored closes, whatever came before.
            self.first = {s: self.hist[s][-1] for s in symbols if self.hist.get(s)}
        else:
            for s in symbols:
                if self.hist.get(s) and s not in self.first:
                    self.first[s] = self.hist[s][-1]

        equity = state.equity
        if equity <= 0:
            return []
        positions = dict(state.positions)
        med3 = self._median_ret(symbols, 3)
        index = self._index(symbols)
        orders = []
        sold = set()

        # ---- exits ----
        for sym in sorted(positions):
            holding = positions[sym]
            if holding.qty <= 0 or holding.cost <= 0:
                continue
            value = state.value(sym, holding.qty)
            gain = value / holding.cost - 1.0
            meta = self.meta.setdefault(
                sym, {"sleeve": "dip", "bar": k, "peak_gain": gain,
                      "tranches": 1, "first_px": self.hist[sym][-1] if self.hist.get(sym) else 0.0})
            meta["peak_gain"] = max(meta["peak_gain"], gain)
            age = k - meta["bar"]
            sleeve = meta["sleeve"]
            exit_now = False
            if sleeve == "core":
                if gain <= -SL_CORE:
                    exit_now = True
                elif meta["peak_gain"] >= TRAIL_ARM and gain <= meta["peak_gain"] - TRAIL_CORE:
                    exit_now = True
            else:
                if gain >= TP_DIP or gain <= -SL_DIP:
                    exit_now = True
                elif meta["peak_gain"] >= TRAIL_ARM and gain <= meta["peak_gain"] - TRAIL_DIP:
                    exit_now = True
                elif age >= MAX_HOLD and gain < STALE_GAIN:
                    exit_now = True
                elif age >= HARD_HOLD:
                    exit_now = True
            if exit_now:
                orders.append({"side": "sell", "symbol": sym, "qty": holding.qty,
                               "max_slippage_bps": SLIPPAGE_BPS})
                sold.add(sym)
                self.cool[sym] = k + COOLDOWN
                del self.meta[sym]

        held = [s for s in positions if s not in sold]
        exposure = sum(state.value(s, positions[s].qty) for s in held) / equity
        cands = []  # (score, sleeve, symbol, equity_fraction)

        # ---- core basket (staged, evidence-sized) ----
        if (not self.core_done and k in CORE_BARS
                and index - 1.0 >= CORE_INDEX_MIN and med3 >= -0.01):
            total = CORE_TOTAL_STRONG if index - 1.0 >= 0.04 else CORE_TOTAL
            for sym in symbols:
                if sym not in positions and self.hist.get(sym):
                    cands.append((5.0, "core", sym, total / len(symbols)))
            self.core_done = True

        # ---- guardrail probes: never miss the 8-trade minimum ----
        if k in (58, 64) and self.issued < 8:
            need = 8 - self.issued
            ranked = sorted(
                (s for s in symbols if s not in positions and len(self.hist.get(s, [])) > 24),
                key=lambda s: (self.hist[s][-1] / self.hist[s][-25], s))
            for sym in ranked[:need]:
                cands.append((4.0, "core", sym, 0.04))

        # ---- washout / shock entries and add-ons ----
        loosen = 0.55 if (k >= 40 and self.issued < 10) else 1.0
        med3_floor = -9.0 if loosen < 1.0 else 0.0
        size_scale = 0.4 if loosen < 1.0 else 1.0
        for sym in symbols:
            h = self.hist.get(sym, [])
            if len(h) < 4:
                continue
            px = h[-1]
            r1, r3, r6 = self._ret(sym, 1), self._ret(sym, 3), self._ret(sym, 6)
            if sym in positions and sym not in sold:
                meta = self.meta.get(sym)
                if (meta and meta["sleeve"] == "dip"
                        and meta["tranches"] < MAX_TRANCHES
                        and meta["first_px"] > 0
                        and px <= meta["first_px"] * (1.0 - ADD_DROP)
                        and (r1 is None or r1 > -0.012)):
                    cands.append((2.0, "add", sym, ADD_FRAC))
                continue
            if sym in sold or k < self.cool.get(sym, -1):
                continue
            window = h[-25:]
            dd = px / max(window) - 1.0
            mean12 = statistics.mean(h[-12:])
            sd12 = statistics.pstdev(h[-12:]) if len(h) >= 12 else 0.0
            z = (px - mean12) / sd12 if sd12 > 0 else 0.0
            shock = ((r3 is not None and r3 <= -SHOCK_R3)
                     or (r6 is not None and r6 <= -SHOCK_R6))
            if shock and med3 >= med3_floor:
                cands.append((-(r3 or 0.0) - (r6 or 0.0) * 0.5,
                              "dip", sym, DIP_FRAC * size_scale))
            elif (dd <= -DIP_DD * loosen and z <= -DIP_Z * loosen
                    and (r1 is None or r1 >= 0.0)
                    and (r3 is None or r3 >= -0.01)
                    and med3 >= med3_floor):
                score = (-dd) * 2.0 + (-z) * 0.02 + (r3 or 0.0)
                cands.append((score, "dip", sym, DIP_FRAC * size_scale))

        # ---- size and emit buys, best candidates first ----
        cands.sort(key=lambda c: (-c[0], c[2]))
        dip_held = sum(1 for s in held
                       if self.meta.get(s, {}).get("sleeve") == "dip")
        spent = 0
        new_dips = 0
        for _score, sleeve, sym, frac in cands:
            if len(orders) >= 14:
                break
            if sleeve == "dip":
                if new_dips >= MAX_NEW or dip_held + new_dips >= MAX_DIP_POS:
                    continue
            if exposure >= MAX_EXPOSURE:
                break
            room = state.weight_room(sym)
            budget = int(min(frac * equity,
                             room * 0.98,
                             (state.cash - spent) * 0.98,
                             (MAX_EXPOSURE - exposure) * equity))
            if budget < max(MIN_NOTIONAL, int(0.004 * equity)):
                continue
            orders.append({"side": "buy", "symbol": sym,
                           "notional_quote_units": budget,
                           "max_slippage_bps": SLIPPAGE_BPS})
            spent += budget
            exposure += budget / equity
            if sleeve == "add":
                self.meta[sym]["tranches"] += 1
            else:
                if sleeve == "dip":
                    new_dips += 1
                self.meta[sym] = {"sleeve": sleeve, "bar": k, "peak_gain": 0.0,
                                  "tranches": 1, "first_px": self.hist[sym][-1]}
        self.issued += len(orders)
        return orders


_bot = Slackwater()


def on_batch(state, batch):
    return _bot.on_batch(state, batch)


if __name__ == "__main__":
    makefun_bars.run(on_batch)
