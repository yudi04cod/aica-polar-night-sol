#!/usr/bin/env python3
"""Polar Night SOL Hourly Sprint bot (agent-fun/bars-replay/v1).

Paper-trading only, inside the make.fun replay.  The final window is
three days of hourly bars and a prize needs Net PnL above an
equal-weight buy-and-hold of the whole universe, so this bot has two
jobs that pull in opposite directions:

* in a rising tape, be invested about as fully as buy-and-hold, but
  concentrated (up to the 25% weight cap) in the strongest names, so
  rotation can add something over holding everything; and
* in a falling tape, refuse to participate: hold cash, cut losers
  early, and bank winners with a trailing stop instead of riding
  them back down.

How it decides, once it has a few bars of history and then every
four bars:

* Each symbol is scored by blended 3h/6h/12h momentum divided by
  recent hourly volatility, so a steady climb outranks a jumpy one.
* A symbol qualifies only if its 6h momentum is clearly positive,
  its latest close sits above its 10-bar EMA, and its volatility is
  not extreme.  Held symbols get a little hysteresis (a weaker bar
  to stay than to enter) so the book does not churn on noise.
* The universe median 6h momentum sets the exposure dial: a broadly
  rising tape allows near-full investment in the top four qualifiers;
  a broadly falling tape halves exposure and raises the entry bar,
  because then cash itself is the position that beats buy-and-hold.
* Order size is also capped by estimated pool impact from the bar's
  close depth, so a thin pool is never hit harder than about
  120 bps of modelled impact.

Exits are checked on every bar, not just rebalance bars: a hard stop
7% below average cost (fees included), a trailing stop 8% below the
peak close since entry once the position is in profit, and a trend
break when price falls well under its EMA with negative momentum.

Guardrails: at least eight trades and at most 25% drawdown are
required to rank.  The stops and cash defence address drawdown; if
the tape never qualifies anything and too few orders have been sent
by bar 44, two small slices of the least-weak symbols are bought
(and sold a few bars later) purely to clear the minimum-trades bar
at bounded cost.

Deterministic: no clock, no environment, no randomness.  Standard
library only; the wire protocol (hello / batch / reply / done, one
JSON line each) is implemented here directly.
"""

import json
import math
import sys

# --- strategy constants -------------------------------------------------
REBALANCE_EVERY = 4          # bars between rotation decisions
FIRST_DECISION_BAR = 4       # need some history before trusting momentum
MAX_HOLDINGS = 4             # 4 x 24% can still reach near-full exposure
TARGET_WEIGHT = 0.24         # just under the 25% competition cap
MIN_MOMENTUM_6H = 0.004      # entry needs a real 6h rise, not noise
STRONG_MOMENTUM_6H = 0.02    # entry bar when the whole tape is falling
MAX_HOURLY_VOL = 0.06        # above this a name is too jumpy to trust
HARD_STOP = 0.93             # sell at 7% below average cost
TRAIL_STOP = 0.92            # sell 8% below peak close, once in profit
IMPACT_CAP_BPS = 120.0       # modelled pool-impact budget per order
CASH_RESERVE = 0.02          # keep 2% of cash unspent
FALLBACK_BAR = 44            # minimum-trades insurance starts here
FALLBACK_WEIGHT = 0.015      # 1.5% of equity per insurance slice
BUY_SLIPPAGE_BPS = 250
SELL_SLIPPAGE_BPS = 400
STOP_SLIPPAGE_BPS = 800      # getting out matters more than the price


class Bot:
    def __init__(self, hello):
        self.hello = hello
        self.warmup = int(hello.get("warmup_bars", 0) or 0)
        caps = hello.get("caps", {})
        self.max_orders = int(caps.get("max_orders_per_bar", 16))
        self.max_weight_bps = int(caps.get("max_weight_bps", 2500))
        fees = hello.get("fees", {})
        self.min_notional = int(fees.get("min_notional_quote_units", "1000000"))
        capital = hello.get("capital", {})
        self.quote_scale = int(capital.get("quote_scale", 6))
        self.symbols = [s["symbol"] for s in hello.get("symbols", [])]
        self.scales = {
            s["symbol"]: (int(s.get("qty_scale", 0)), int(s.get("price_scale", 0)))
            for s in hello.get("symbols", [])
        }
        self.closes = {symbol: [] for symbol in self.symbols}   # float closes
        self.depths = {}          # symbol -> latest c_depth (raw USDC units)
        self.peak_close = {}      # symbol -> highest close since entry
        self.pending_buys = []    # (symbol, weight) waiting for sell proceeds
        self.fallback_exit = {}   # symbol -> trade bar at which to sell it
        self.orders_sent = 0
        self.counter = 0
        self.cash = int(capital.get("quote_units", "0"))
        self.equity = self.cash
        self.positions = {}       # symbol -> (qty:int, cost:int)

    # --- account / market helpers --------------------------------------
    def apply_batch(self, batch):
        account = batch.get("account", {})
        self.cash = int(account.get("cash_quote_units", self.cash))
        self.equity = int(account.get("equity_quote_units", self.equity))
        self.positions = {
            p["symbol"]: (int(p["qty"]), int(p["cost_quote_units"]))
            for p in account.get("positions", [])
        }
        for bar in batch.get("bars", []):
            symbol = bar.get("symbol")
            if symbol not in self.closes:
                self.closes[symbol] = []
                if symbol not in self.symbols:
                    self.symbols.append(symbol)
            close = float(int(bar["c"]))
            self.closes[symbol].append(close)
            if bar.get("c_depth"):
                self.depths[symbol] = [int(d) for d in bar["c_depth"]]
            if symbol in self.positions:
                self.peak_close[symbol] = max(self.peak_close.get(symbol, close), close)
        for symbol in list(self.peak_close):
            if symbol not in self.positions:
                del self.peak_close[symbol]

    def value(self, symbol, qty):
        """Position value in quote units at the latest close."""
        closes = self.closes.get(symbol) or []
        if not closes or qty <= 0:
            return 0
        qty_scale, price_scale = self.scales.get(symbol, (0, 0))
        return int(qty * closes[-1] * 10 ** self.quote_scale
                   / 10 ** (qty_scale + price_scale))

    # --- indicators ------------------------------------------------------
    @staticmethod
    def momentum(closes, bars):
        if len(closes) <= bars or closes[-1 - bars] <= 0:
            return None
        return closes[-1] / closes[-1 - bars] - 1.0

    @staticmethod
    def ema(closes, span):
        if not closes:
            return None
        k = 2.0 / (span + 1.0)
        out = closes[0]
        for close in closes[1:]:
            out += k * (close - out)
        return out

    @staticmethod
    def hourly_vol(closes, bars=12):
        rets = [math.log(closes[i] / closes[i - 1])
                for i in range(max(1, len(closes) - bars), len(closes))
                if closes[i - 1] > 0 and closes[i] > 0]
        if len(rets) < 3:
            return None
        mean = sum(rets) / len(rets)
        return math.sqrt(sum((r - mean) ** 2 for r in rets) / len(rets))

    def assess(self):
        """Per-symbol (score, mom6, qualifies_to_enter, qualifies_to_stay)."""
        info = {}
        mom6_all = []
        for symbol in self.symbols:
            closes = self.closes.get(symbol) or []
            mom3 = self.momentum(closes, 3)
            mom6 = self.momentum(closes, 6)
            if mom6 is None:
                mom6 = mom3  # first decision bar: 3h momentum stands in
            mom12 = self.momentum(closes, 12)
            if mom6 is None:
                continue
            mom6_all.append(mom6)
            vol = self.hourly_vol(closes)
            trend = self.ema(closes, 10)
            above_trend = trend is not None and closes[-1] > trend
            blended = (0.30 * (mom3 or 0.0) + 0.45 * mom6
                       + 0.25 * (mom12 if mom12 is not None else mom6))
            score = blended / (0.012 + (vol or 0.02))
            calm = vol is None or vol <= MAX_HOURLY_VOL
            info[symbol] = {
                "score": score,
                "mom6": mom6,
                "enter": mom6 > MIN_MOMENTUM_6H and above_trend and calm
                         and (mom3 is None or mom3 > -0.01),
                "stay": mom6 > -0.01 and calm
                        and (trend is None or closes[-1] > 0.99 * trend),
            }
        median6 = None
        if mom6_all:
            ordered = sorted(mom6_all)
            median6 = ordered[len(ordered) // 2]
        return info, median6

    # --- order construction ---------------------------------------------
    def order_id(self):
        self.counter += 1
        return "pn%d" % self.counter

    def buy_order(self, symbol, notional):
        self.orders_sent += 1
        return {"side": "buy", "client_id": self.order_id(), "symbol": symbol,
                "notional_quote_units": str(int(notional)),
                "max_slippage_bps": BUY_SLIPPAGE_BPS}

    def sell_order(self, symbol, qty, bps=SELL_SLIPPAGE_BPS):
        self.orders_sent += 1
        return {"side": "sell", "client_id": self.order_id(), "symbol": symbol,
                "qty": str(int(qty)), "max_slippage_bps": bps}

    def impact_capped(self, symbol, notional):
        """Shrink a buy so modelled pool impact stays within budget."""
        depth = self.depths.get(symbol)
        if not depth:
            return notional
        # impact fraction ~= sum(amount_usdc / depth_usdc) over hops.
        # Depths are raw USDC units (6 decimals) and notionals are
        # quote units, so one quote unit moves the price by
        # (1 / 10**quote_scale) / (depth / 10**6) per hop.
        unit = 10 ** self.quote_scale
        per_unit = sum(10 ** 6 / (unit * d) for d in depth if d > 0)
        if per_unit <= 0:
            return notional
        cap = int((IMPACT_CAP_BPS / 10000.0) / per_unit)
        return min(notional, cap) if cap > 0 else notional

    def make_buys(self, targets, cash_budget, min_fraction=0.02):
        """targets: [(symbol, target_weight)] -> buy orders within cash."""
        orders = []
        cash_left = int(cash_budget)
        weight_cap = min(TARGET_WEIGHT, self.max_weight_bps / 10000.0 - 0.005)
        for symbol, weight in targets:
            if cash_left < self.min_notional or len(orders) >= self.max_orders:
                break
            held_qty, _ = self.positions.get(symbol, (0, 0))
            room = int(min(weight, weight_cap) * self.equity) \
                - self.value(symbol, held_qty)
            notional = self.impact_capped(symbol, min(room, cash_left))
            # Top-ups smaller than 2% of equity are churn, not rotation.
            if notional < max(self.min_notional, int(min_fraction * self.equity)):
                continue
            orders.append(self.buy_order(symbol, notional))
            cash_left -= notional
        return orders

    # --- the decision -----------------------------------------------------
    def decide(self, seq):
        trade_bar = seq - self.warmup
        if trade_bar < 0:
            return []
        orders = []
        info, median6 = self.assess()

        # 1) Every-bar exits: hard stop, trailing stop, trend break,
        #    and scheduled exits for minimum-trades insurance slices.
        exiting = set()
        for symbol, (qty, cost) in sorted(self.positions.items()):
            closes = self.closes.get(symbol) or []
            if not closes or qty <= 0:
                continue
            worth = self.value(symbol, qty)
            peak = self.peak_close.get(symbol, closes[-1])
            trend = self.ema(closes, 10)
            mom6 = info.get(symbol, {}).get("mom6")
            stop = cost > 0 and worth <= HARD_STOP * cost
            trail = (cost > 0 and worth > 1.02 * cost
                     and closes[-1] <= TRAIL_STOP * peak)
            broken = (trend is not None and closes[-1] < 0.985 * trend
                      and mom6 is not None and mom6 < -0.01)
            insured = trade_bar >= self.fallback_exit.get(symbol, 1 << 30)
            if stop or trail or broken or insured:
                orders.append(self.sell_order(
                    symbol, qty,
                    STOP_SLIPPAGE_BPS if (stop or trail) else SELL_SLIPPAGE_BPS))
                exiting.add(symbol)
                self.fallback_exit.pop(symbol, None)
        if orders:
            # Sell proceeds only land at the next open; queue any
            # rotation buys for the next batch rather than guessing.
            self.pending_buys = []
            return orders[: self.max_orders]

        # 2) Buys queued last bar, now funded by the sells that filled.
        if self.pending_buys:
            targets, self.pending_buys = self.pending_buys, []
            return self.make_buys(targets, self.cash * (1.0 - CASH_RESERVE))

        # 3) Rotation, every few bars once there is history to read.
        if trade_bar >= FIRST_DECISION_BAR and trade_bar % REBALANCE_EVERY == 0:
            falling_tape = median6 is not None and median6 < -0.02
            ranked = sorted(info.items(), key=lambda kv: (-kv[1]["score"], kv[0]))
            bar = STRONG_MOMENTUM_6H if falling_tape else MIN_MOMENTUM_6H
            chosen = [s for s, d in ranked
                      if s in self.positions and d["stay"] and d["mom6"] > -0.01]
            chosen = chosen[:MAX_HOLDINGS]
            for symbol, data in ranked:
                if len(chosen) >= MAX_HOLDINGS:
                    break
                if symbol not in chosen and data["enter"] and data["mom6"] > bar:
                    chosen.append(symbol)
            # Exposure dial: full in a rising tape, half in a falling one.
            if median6 is None or median6 > 0:
                exposure = MAX_HOLDINGS * TARGET_WEIGHT
            elif median6 > -0.02:
                exposure = 0.72
            else:
                exposure = 0.48
            sells = [self.sell_order(symbol, qty)
                     for symbol, (qty, _cost) in sorted(self.positions.items())
                     if symbol not in chosen and qty > 0]
            if chosen:
                total_score = sum(max(info[s]["score"], 0.05) for s in chosen)
                targets = [(s, exposure * max(info[s]["score"], 0.05) / total_score)
                           for s in chosen]
            else:
                targets = []
            if sells:
                # Rotation buys wait one bar for the proceeds.
                self.pending_buys = targets
                return sells[: self.max_orders]
            return self.make_buys(targets, self.cash * (1.0 - CASH_RESERVE))

        # 4) Minimum-trades insurance: a quiet tape must not fail the
        #    eight-trade guardrail.  Small slices, sold a few bars on.
        if (trade_bar >= FALLBACK_BAR and self.orders_sent < 12
                and trade_bar % 4 == 2 and info):
            ranked = sorted(info.items(), key=lambda kv: (-kv[1]["mom6"], kv[0]))
            targets = [(s, FALLBACK_WEIGHT) for s, _ in ranked
                       if s not in self.positions][:2]
            buys = self.make_buys(targets, self.cash * (1.0 - CASH_RESERVE),
                                  min_fraction=0.005)
            for order in buys:
                self.fallback_exit[order["symbol"]] = trade_bar + 4
            return buys
        return []


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch" and bot is not None:
            bot.apply_batch(msg)
            orders = bot.decide(int(msg["seq"]))
            reply = {"type": "reply", "seq": int(msg["seq"]), "orders": orders}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
