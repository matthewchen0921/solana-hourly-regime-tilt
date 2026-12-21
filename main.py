"""Regime-Tilted Solana Rotation: a bars-replay/v1 paper-trading bot.

Long-only, deterministic, standard library only. It opens close to
buy-and-hold (90% of equity split equally over the priced universe),
then every 12 bars sets gross exposure from the median asset's trailing
12-hour log return, clamp(0.60 + 35 * median12, 0.05, 1.00), spread
over all assets with weights proportional to exp(15 * score) where
score = 0.7 * return12h - 0.2 * return48h, each capped at 24% of
equity. A median 3-hour fall over 3% trims every position to 5% of
equity at once; past a 10% drawdown gross exposure is capped at 35%.
Drifts under 2% of equity are left alone to save fees, and buys wait
one bar after sells so the proceeds fund them. Paper money only.

The gate is deliberately asymmetric in effect: full exposure needs only
a mildly rising median asset, while a falling tape is cut toward cash
within one 12-bar check, because the prize requires beating a fully
invested buy-and-hold and the cheapest way to do that is to be out of
the way of broad falls while staying in for broad rises.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars  # noqa: E402

OPEN_FRACTION = 0.90
REBALANCE_EVERY = 12
GATE_BASE = 0.60
GATE_SLOPE = 35.0
GATE_FLOOR = 0.05
TILT = 15.0
W_MOMENTUM = 0.7
W_REVERSAL = 0.2
MAX_WEIGHT = 0.24
BAND = 0.02
CRASH_3H = -0.03
CRASH_TARGET = 0.05
DRAWDOWN_TRIGGER = 0.90
DRAWDOWN_GROSS_CAP = 0.35
MAX_SLIPPAGE_BPS = 1000

history = {}          # symbol -> [close, ...] one entry per batch seen
peak_equity = 0
orders_sent = 0
last_crash_bar = -100
pending_buys = None   # {symbol: target value in quote units} for next bar
opened = False


def log_return(symbol, bars):
    closes = history.get(symbol) or []
    if len(closes) <= bars:
        return None
    now, then = closes[-1], closes[-1 - bars]
    if not now or not then:
        return None
    return math.log(now / then)


def median(values):
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return 0.5 * (ordered[mid - 1] + ordered[mid])


def position_value(state, symbol):
    holding = state.positions.get(symbol)
    if holding is None or holding.qty <= 0:
        return 0
    return state.value(symbol, holding.qty)


def orders_toward(state, targets, band):
    """Orders moving each position toward its target value (quote units).

    Sells go now; if there are also buys they are deferred to the next
    bar (returned via pending_buys) so sell proceeds can fund them.
    """
    global pending_buys, orders_sent
    equity = state.equity
    sells, buys = [], {}
    for symbol, target in targets.items():
        current = position_value(state, symbol)
        delta = target - current
        if abs(delta) < band * equity:
            continue
        if delta < 0:
            holding = state.positions.get(symbol)
            if holding is None or current <= 0:
                continue
            qty = holding.qty * min(-delta, current) // current
            if qty > 0:
                sells.append({"side": "sell", "symbol": symbol, "qty": int(qty),
                              "max_slippage_bps": MAX_SLIPPAGE_BPS})
        else:
            buys[symbol] = delta
    if sells and buys:
        pending_buys = {s: targets[s] for s in buys}
        orders_sent += len(sells)
        return sells
    return sells + buy_orders(state, buys)


def buy_orders(state, deltas):
    """Buy orders for {symbol: wanted extra value}, scaled to the cash."""
    global orders_sent
    min_notional = int(state.hello["fees"]["min_notional_quote_units"])
    total = sum(deltas.values())
    if total <= 0 or state.cash <= 0:
        return []
    scale = min(1.0, 0.99 * state.cash / total)
    orders = []
    for symbol in sorted(deltas):
        amount = int(deltas[symbol] * scale)
        room = state.weight_room(symbol)
        amount = min(amount, room)
        if amount >= min_notional:
            orders.append({"side": "buy", "symbol": symbol,
                           "notional_quote_units": amount,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
    orders_sent += len(orders)
    return orders


def gated_targets(state, symbols):
    """Target values from the regime gate and the tilted weights."""
    equity = state.equity
    r12 = {s: log_return(s, 12) for s in symbols}
    known = [v for v in r12.values() if v is not None]
    if not known:
        return None
    gross = min(1.0, max(GATE_FLOOR, GATE_BASE + GATE_SLOPE * median(known)))
    if peak_equity and equity < DRAWDOWN_TRIGGER * peak_equity:
        gross = min(gross, DRAWDOWN_GROSS_CAP)
    weights = {}
    for symbol in symbols:
        momentum = r12[symbol] if r12[symbol] is not None else 0.0
        longer = log_return(symbol, 48)
        if longer is None:
            closes = history.get(symbol) or []
            longer = math.log(closes[-1] / closes[0]) if len(closes) > 1 and closes[0] else 0.0
        score = W_MOMENTUM * momentum - W_REVERSAL * longer
        weights[symbol] = math.exp(TILT * score)
    # Normalise, then cap each weight at MAX_WEIGHT, redistributing the
    # excess over the uncapped names (a few passes always settle here).
    total = sum(weights.values())
    weights = {s: gross * w / total for s, w in weights.items()}
    for _ in range(len(symbols)):
        excess = sum(w - MAX_WEIGHT for w in weights.values() if w > MAX_WEIGHT)
        if excess <= 0:
            break
        uncapped = [s for s, w in weights.items() if w < MAX_WEIGHT]
        if not uncapped:
            break
        for symbol in weights:
            if weights[symbol] > MAX_WEIGHT:
                weights[symbol] = MAX_WEIGHT
        share = excess / len(uncapped)
        for symbol in uncapped:
            weights[symbol] += share
    return {s: int(weights[s] * equity) for s in symbols}


def on_batch(state, batch):
    global peak_equity, pending_buys, last_crash_bar, opened
    symbols = [s["symbol"] for s in state.hello["symbols"]]
    for symbol in symbols:
        history.setdefault(symbol, []).append(state.close(symbol) or 0)
    peak_equity = max(peak_equity, state.equity)
    if state.warming_up:
        return []
    priced = [s for s in symbols if state.close(s)]
    if not priced:
        return []
    traded = state.seq - state.warmup_bars

    if pending_buys is not None:
        targets, pending_buys = pending_buys, None
        deltas = {s: t - position_value(state, s) for s, t in targets.items()}
        return buy_orders(state, {s: d for s, d in deltas.items() if d > 0})

    if not opened:
        opened = True
        if state.warmup_bars >= REBALANCE_EVERY:
            targets = gated_targets(state, priced)
            if targets:
                return orders_toward(state, targets, BAND)
        slice_value = int(OPEN_FRACTION * state.equity / len(priced))
        return orders_toward(state, {s: slice_value for s in priced}, 0.0)

    # Crash trim: a fast broad fall cuts exposure without waiting for
    # the next 12-bar check.
    r3 = [v for v in (log_return(s, 3) for s in priced) if v is not None]
    invested = sum(position_value(state, s) for s in priced)
    if (r3 and median(r3) < CRASH_3H and traded - last_crash_bar >= 6
            and invested > 0.35 * state.equity):
        last_crash_bar = traded
        target = int(CRASH_TARGET * state.equity)
        return orders_toward(state, {s: target for s in priced}, 0.0)

    if traded > 0 and traded % REBALANCE_EVERY == 0:
        targets = gated_targets(state, priced)
        if targets:
            return orders_toward(state, targets, BAND)

    # Trade-count guard: a dead-flat tape may never drift past the band,
    # so force one tight-band rebalance late enough to clear 8 trades.
    if traded == 60 and orders_sent < 10:
        targets = gated_targets(state, priced)
        if targets:
            return orders_toward(state, targets, 0.005)
    return []


if __name__ == "__main__":
    makefun_bars.run(on_batch)
