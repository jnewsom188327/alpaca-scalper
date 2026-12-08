import os
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

from alpaca.data.historical.option import OptionHistoricalDataClient
from alpaca.data.historical.stock import StockHistoricalDataClient
from alpaca.data.requests import OptionLatestQuoteRequest, StockLatestTradeRequest
from alpaca.trading.client import TradingClient
from alpaca.trading.enums import AssetStatus, ContractType, OrderSide, TimeInForce
from alpaca.trading.requests import GetOptionContractsRequest, LimitOrderRequest


# ==========================================
# EASY SETTINGS (Adjust anytime)
# ==========================================
PAPER_MODE = True            # Keep True until paper fills look solid!
UNDERLYING = "SPY"           # SPY on Alpaca
QTY = 1                      # Start with 1 contract while testing
SLICE_ARM_PCT = 0.08         # Arm green ratchet at +8%
BASE_LOCK_PCT = 0.03         # Lock +3% green floor once armed
DIP_LIMIT_PCT = 0.05         # Resting limit 5% below current bid
HARD_STOP_PCT = 0.16         # Max loss per trade (-16%)
DAILY_MAX_LOSS = 150.0       # Auto-stop for the day at -$150
MAX_SPREAD = 0.03            # Skip if bid-ask spread > $0.03


@dataclass
class Tick:
    ts: float
    bid: float
    ask: float
    last: float

    @property
    def spread(self) -> float:
        return max(0.0, self.ask - self.bid)


@dataclass
class Lot:
    symbol: str
    side_label: str
    qty: int
    entry_price: float
    opened_ts: float
    peaked_price: float
    ratchet_floor_pct: Optional[float] = None


class AlpacaHandsOffScalper:
    def __init__(self, api_key: str, secret_key: str, paper: bool = True):
        self.trading = TradingClient(api_key, secret_key, paper=paper)
        self.opt_data = OptionHistoricalDataClient(api_key, secret_key)
        self.stk_data = StockHistoricalDataClient(api_key, secret_key)

        self.active_side = ContractType.CALL  # Alternates CALL <-> PUT on wins
        self.symbol: Optional[str] = None
        self.tape: deque[Tick] = deque()
        self.lot: Optional[Lot] = None

        self.pending_buy_id: Optional[str] = None
        self.pending_buy_px: Optional[float] = None
        self.pending_buy_ts: float = 0.0

        self.realized_pnl: float = 0.0
        self.slices_won: int = 0
        self.last_exit_ts: float = 0.0
        self.last_contract_refresh: float = 0.0
        self.last_seen_px: Optional[float] = None
        self.last_move_ts: float = 0.0

    @staticmethod
    def _tick_px(px: float) -> float:
        return max(0.01, round(px, 2))

    def _get_spot(self) -> float:
        req = StockLatestTradeRequest(symbol_or_symbols=UNDERLYING)
        res = self.stk_data.get_stock_latest_trade(req)
        return float(res[UNDERLYING].price)

    def _pick_best_contract(self, ctype: ContractType) -> Optional[str]:
        spot = self._get_spot()
        today = datetime.now(timezone.utc).date()
        max_exp = today + timedelta(days=2)

        req = GetOptionContractsRequest(
            underlying_symbols=[UNDERLYING],
            status=AssetStatus.ACTIVE,
            expiration_date_gte=today,
            expiration_date_lte=max_exp,
            type=ctype,
            strike_price_gte=str(round(spot - 3, 2)),
            strike_price_lte=str(round(spot + 3, 2)),
            limit=20,
        )
        contracts = self.trading.get_option_contracts(req).option_contracts or []
        if not contracts:
            return None

        contracts.sort(key=lambda c: (c.expiration_date, abs(float(c.strike_price) - spot)))
        candidates = [c.symbol for c in contracts[:6]]
        quotes = self.opt_data.get_option_latest_quote(OptionLatestQuoteRequest(symbol_or_symbols=candidates))

        best_sym = None
        best_score = 999.0
        for sym in candidates:
            q = quotes.get(sym)
            if not q or not q.bid_price or not q.ask_price:
                continue
            bid, ask = float(q.bid_price), float(q.ask_price)
            mid = (bid + ask) / 2.0
            spread = ask - bid
            if 0.65 <= mid <= 2.30 and spread <= MAX_SPREAD:
                score = spread + abs(mid - 1.25) * 0.02
                if score < best_score:
                    best_score = score
                    best_sym = sym
        return best_sym

    def _get_option_tick(self, sym: str) -> Optional[Tick]:
        res = self.opt_data.get_option_latest_quote(OptionLatestQuoteRequest(symbol_or_symbols=sym))
        q = res.get(sym)
        if not q or not q.bid_price or not q.ask_price:
            return None
        bid, ask = float(q.bid_price), float(q.ask_price)
        return Tick(ts=time.monotonic(), bid=bid, ask=ask, last=(bid + ask) / 2.0)

    def _submit_limit(self, sym: str, side: OrderSide, qty: int, price: float) -> str:
        req = LimitOrderRequest(
            symbol=sym,
            qty=qty,
            side=side,
            time_in_force=TimeInForce.DAY,
            limit_price=self._tick_px(price),
        )
        return str(self.trading.submit_order(order_data=req).id)

    def _cancel_safe(self, order_id: str) -> None:
        try:
            self.trading.cancel_order_by_id(order_id)
        except Exception:
            pass

    def _detect_flush_stall(self, t: Tick, now: float) -> bool:
        while self.tape and (now - self.tape[0].ts) > 40.0:
            self.tape.popleft()
        if len(self.tape) < 5:
            return False
        hi = max(x.last for x in self.tape)
        lo = min(x.last for x in self.tape)
        if hi <= 0 or ((hi - t.last) / hi) < 0.055:
            return False
        last_lo_ts = max(x.ts for x in self.tape if x.last <= lo + 1e-9)
        return (now - last_lo_ts) >= 2.5 and t.last <= lo * 1.03

    def _ratchet_floor(self, peak_gain: float) -> Optional[float]:
        if peak_gain < SLICE_ARM_PCT:
            return None
        steps = int((peak_gain - SLICE_ARM_PCT) // 0.05)
        floor = BASE_LOCK_PCT + steps * 0.04
        return min(floor, peak_gain - 0.02)

    def _close_position(self, t: Tick, reason: str) -> None:
        if not self.lot:
            return
        lot = self.lot
        self.lot = None
        sell_px = self._tick_px(t.bid - 0.01)
        self._submit_limit(lot.symbol, OrderSide.SELL, lot.qty, sell_px)
        pnl = (sell_px - lot.entry_price) * lot.qty * 100.0
        self.realized_pnl += pnl
        self.last_exit_ts = t.ts
        if pnl > 0:
            self.slices_won += 1
            self.active_side = ContractType.PUT if self.active_side == ContractType.CALL else ContractType.CALL
            self.symbol = None
            self.tape.clear()
        print(f"[EXIT:{reason}] {lot.symbol} in={lot.entry_price:.2f} out={sell_px:.2f} pnl={pnl:+.2f} | day={self.realized_pnl:+.2f} wins={self.slices_won}")

    def run(self) -> None:
        print(f"Starting Alpaca Hands-Off Scalper | Paper={PAPER_MODE} | Underlying={UNDERLYING}")
        while True:
            t0 = time.monotonic()
            try:
                if self.realized_pnl <= -abs(DAILY_MAX_LOSS):
                    print(f"[STOP] Daily max loss hit ({self.realized_pnl:+.2f}). Halting.")
                    break

                now = time.monotonic()
                if not self.lot and not self.pending_buy_id:
                    if not self.symbol or (now - self.last_contract_refresh) > 120.0:
                        picked = self._pick_best_contract(self.active_side)
                        if picked and picked != self.symbol:
                            self.symbol = picked
                            self.tape.clear()
                            print(f"[WATCHING] {self.symbol} ({self.active_side.value})")
                        self.last_contract_refresh = now

                if not self.symbol:
                    time.sleep(2.0)
                    continue

                tick = self._get_option_tick(self.symbol)
                if not tick:
                    time.sleep(0.5)
                    continue

                now = tick.ts
                self.tape.append(tick)

                if self.last_seen_px is None or abs(tick.last - self.last_seen_px) >= 0.005:
                    self.last_seen_px = tick.last
                    self.last_move_ts = now
                frozen_sec = now - self.last_move_ts

                # 1. Check pending 5%-under limit order
                if self.pending_buy_id and self.pending_buy_px is not None:
                    order = self.trading.get_order_by_id(self.pending_buy_id)
                    status = str(getattr(order, "status", "")).lower()
                    if "filled" in status:
                        fill_px = float(getattr(order, "filled_avg_price", None) or self.pending_buy_px)
                        self.lot = Lot(self.symbol, self.active_side.value, QTY, fill_px, now, fill_px)
                        print(f"[FILLED] {self.symbol} qty={QTY} @ {fill_px:.2f}")
                        self.pending_buy_id = None
                        self.pending_buy_px = None
                    elif (now - self.pending_buy_ts) > 20.0:
                        self._cancel_safe(self.pending_buy_id)
                        self.pending_buy_id = None
                        self.pending_buy_px = None

                # 2. Manage active trade (Green Ratchet + Stall Scratch + Hard Stop)
                elif self.lot:
                    self.lot.peaked_price = max(self.lot.peaked_price, tick.last)
                    gain = (tick.bid - self.lot.entry_price) / self.lot.entry_price
                    peak_gain = (self.lot.peaked_price - self.lot.entry_price) / self.lot.entry_price
                    loss = (self.lot.entry_price - tick.bid) / self.lot.entry_price

                    floor = self._ratchet_floor(peak_gain)
                    if floor is not None:
                        self.lot.ratchet_floor_pct = max(self.lot.ratchet_floor_pct or floor, floor)

                    if self.lot.ratchet_floor_pct is not None and gain <= self.lot.ratchet_floor_pct:
                        self._close_position(tick, f"ratchet_{self.lot.ratchet_floor_pct:.0%}")
                    elif loss >= HARD_STOP_PCT:
                        self._close_position(tick, "hard_stop")
                    elif (self.lot.peaked_price > self.lot.entry_price and frozen_sec >= 2.0) or (now - self.lot.opened_ts) >= 75.0:
                        self._close_position(tick, "stall_or_timeout")

                # 3. Flat: stage 5%-under limit when flush stalls
                elif (
                    (now - self.last_exit_ts) >= 8.0
                    and tick.spread <= MAX_SPREAD
                    and self._detect_flush_stall(tick, now)
                ):
                    buy_px = self._tick_px(tick.bid * (1.0 - DIP_LIMIT_PCT))
                    self.pending_buy_px = buy_px
                    self.pending_buy_ts = now
                    self.pending_buy_id = self._submit_limit(self.symbol, OrderSide.BUY, QTY, buy_px)
                    print(f"[STAGED] Limit Buy {self.symbol} @ {buy_px:.2f} (bid={tick.bid:.2f})")

            except Exception as e:
                print(f"[WARN] {e}")
                time.sleep(1.0)

            time.sleep(max(0.05, 0.4 - (time.monotonic() - t0)))


if __name__ == "__main__":
    bot = AlpacaHandsOffScalper(
        api_key=os.environ["APCA_API_KEY_ID"],
        secret_key=os.environ["APCA_API_SECRET_KEY"],
        paper=PAPER_MODE,
    )
    bot.run()
