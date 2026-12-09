import json
import os
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

from alpaca.data.historical.option import OptionHistoricalDataClient
from alpaca.data.historical.stock import StockHistoricalDataClient
from alpaca.data.requests import OptionLatestQuoteRequest, StockLatestTradeRequest
from alpaca.trading.client import TradingClient
from alpaca.trading.enums import AssetStatus, ContractType, OrderSide, QueryOrderStatus, TimeInForce
from alpaca.trading.requests import GetOptionContractsRequest, GetOrdersRequest, LimitOrderRequest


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
MAX_DAILY_LOSSES = 2         # Hard cap on losing trades per day
LOSS_COOLDOWN_SEC = 900.0    # 15-minute cooldown after any losing trade
WIN_COOLDOWN_SEC = 15.0      # Short pause after a winning trade
MAX_SPREAD = 0.03            # Skip if bid-ask spread > $0.03
ENTRY_START_ET = (9, 45)     # Start looking for entries at 09:45 ET
ENTRY_CUTOFF_ET = (15, 30)   # No new entries after 15:30 ET
STATE_FILE = Path("bot_state.json")
STATUS_FILE = Path("public/status.json")
ET = ZoneInfo("America/New_York")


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

        self.active_side = ContractType.CALL
        self.symbol: Optional[str] = None
        self.tape: deque[Tick] = deque()
        self.lot: Optional[Lot] = None

        self.pending_buy_id: Optional[str] = None
        self.pending_buy_px: Optional[float] = None
        self.pending_buy_ts: float = 0.0

        self.realized_pnl: float = 0.0
        self.daily_losses: int = 0
        self.slices_won: int = 0
        self.last_exit_ts: float = 0.0
        self.last_loss_ts: float = 0.0
        self.last_contract_refresh: float = 0.0
        self.last_seen_px: Optional[float] = None
        self.last_move_ts: float = 0.0

        self._sync_startup_state()

    @staticmethod
    def _tick_px(px: float) -> float:
        return max(0.01, round(px, 2))

    @staticmethod
    def _today_et_str() -> str:
        return datetime.now(ET).strftime("%Y-%m-%d")

    def _in_entry_window(self) -> bool:
        now_et = datetime.now(ET).time()
        start_t = datetime.now(ET).replace(hour=ENTRY_START_ET[0], minute=ENTRY_START_ET[1], second=0, microsecond=0).time()
        cutoff_t = datetime.now(ET).replace(hour=ENTRY_CUTOFF_ET[0], minute=ENTRY_CUTOFF_ET[1], second=0, microsecond=0).time()
        return start_t <= now_et <= cutoff_t

    def _save_state(self) -> None:
        payload = {
            "date_et": self._today_et_str(),
            "realized_pnl": round(self.realized_pnl, 2),
            "daily_losses": self.daily_losses,
            "slices_won": self.slices_won,
            "active_side": self.active_side.value,
        }
        try:
            STATE_FILE.write_text(json.dumps(payload, indent=2))
        except Exception:
            pass
        try:
            STATUS_FILE.parent.mkdir(parents=True, exist_ok=True)
            STATUS_FILE.write_text(json.dumps({
                **payload,
                "updated_et": datetime.now(ET).strftime("%Y-%m-%d %H:%M:%S ET"),
                "symbol": self.symbol,
                "in_position": self.lot is not None,
                "loss_cooldown_remaining_sec": max(0.0, int(LOSS_COOLDOWN_SEC - (time.monotonic() - self.last_loss_ts))) if self.last_loss_ts else 0,
            }, indent=2))
        except Exception:
            pass

    def _sync_startup_state(self) -> None:
        today_str = self._today_et_str()

        # 1. Load local state if it belongs to today ET
        if STATE_FILE.exists():
            try:
                saved = json.loads(STATE_FILE.read_text())
                if saved.get("date_et") == today_str:
                    self.realized_pnl = float(saved.get("realized_pnl", 0.0))
                    self.daily_losses = int(saved.get("daily_losses", 0))
                    self.slices_won = int(saved.get("slices_won", 0))
                    side_val = str(saved.get("active_side", "call")).lower()
                    self.active_side = ContractType.PUT if side_val == "put" else ContractType.CALL
            except Exception:
                pass

        # 2. Reconcile today's filled option orders directly from Alpaca
        try:
            start_of_day_et = datetime.now(ET).replace(hour=0, minute=0, second=0, microsecond=0)
            orders = self.trading.get_orders(
                GetOrdersRequest(
                    status=QueryOrderStatus.CLOSED,
                    after=start_of_day_et.astimezone(timezone.utc),
                    limit=100,
                )
            ) or []

            # Pair option buys and sells per symbol to compute true realized P&L and loss count
            buys_by_sym: dict[str, list[tuple[float, float]]] = {}
            computed_pnl = 0.0
            computed_losses = 0
            computed_wins = 0

            filled_orders = [
                o for o in orders
                if str(getattr(o, "status", "")).lower().startswith("filled")
                and getattr(o, "filled_avg_price", None) is not None
                and float(getattr(o, "filled_qty", 0) or 0) > 0
            ]
            filled_orders.sort(key=lambda o: str(getattr(o, "filled_at", "") or getattr(o, "created_at", "")))

            for o in filled_orders:
                sym = str(getattr(o, "symbol", ""))
                if len(sym) <= 6:  # Skip stock orders if any
                    continue
                side = getattr(o, "side", None)
                qty = float(getattr(o, "filled_qty", 0))
                px = float(getattr(o, "filled_avg_price", 0))

                if side == OrderSide.BUY:
                    buys_by_sym.setdefault(sym, []).append([qty, px])
                elif side == OrderSide.SELL and buys_by_sym.get(sym):
                    rem_sell = qty
                    while rem_sell > 1e-9 and buys_by_sym[sym]:
                        lot_qty, lot_px = buys_by_sym[sym][0]
                        matched = min(rem_sell, lot_qty)
                        pnl = (px - lot_px) * matched * 100.0
                        computed_pnl += pnl
                        if pnl < -0.01:
                            computed_losses += 1
                        elif pnl > 0.01:
                            computed_wins += 1
                        lot_qty -= matched
                        rem_sell -= matched
                        if lot_qty <= 1e-9:
                            buys_by_sym[sym].pop(0)
                        else:
                            buys_by_sym[sym][0] = [lot_qty, lot_px]

            if filled_orders:
                self.realized_pnl = round(computed_pnl, 2)
                self.daily_losses = max(self.daily_losses, computed_losses)
                self.slices_won = max(self.slices_won, computed_wins)
        except Exception as e:
            print(f"[SYNC-WARN] Could not reconcile today's orders from Alpaca: {e}")

        # 3. Check if an option position is currently open on Alpaca
        try:
            positions = self.trading.get_all_positions() or []
            for p in positions:
                sym = str(getattr(p, "symbol", ""))
                qty = abs(int(float(getattr(p, "qty", 0) or 0)))
                if len(sym) > 6 and qty > 0:
                    avg_entry = float(getattr(p, "avg_entry_price", 0) or 0)
                    cur_px = float(getattr(p, "current_price", avg_entry) or avg_entry)
                    now = time.monotonic()
                    self.symbol = sym
                    self.lot = Lot(
                        symbol=sym,
                        side_label="PUT" if "P" in sym[-9:] else "CALL",
                        qty=qty,
                        entry_price=avg_entry,
                        opened_ts=now,
                        peaked_price=max(avg_entry, cur_px),
                    )
                    print(f"[ADOPTED] Open position on startup: {sym} qty={qty} entry={avg_entry:.2f}")
                    break
        except Exception as e:
            print(f"[SYNC-WARN] Could not check open positions: {e}")

        self._save_state()
        print(
            f"[STARTUP-SYNC] Date={today_str} | DayPnL={self.realized_pnl:+.2f} | "
            f"Losses={self.daily_losses}/{MAX_DAILY_LOSSES} | Wins={self.slices_won}"
        )

    def _get_spot(self) -> float:
        req = StockLatestTradeRequest(symbol_or_symbols=UNDERLYING)
        res = self.stk_data.get_stock_latest_trade(req)
        return float(res[UNDERLYING].price)

    def _pick_best_contract(self, ctype: ContractType) -> Optional[str]:
        spot = self._get_spot()
        today = datetime.now(ET).date()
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
        """Require a meaningful flush (>=6.5%), a brief pause at the low, AND a hook back up."""
        while self.tape and (now - self.tape[0].ts) > 45.0:
            self.tape.popleft()
        if len(self.tape) < 7:
            return False

        recent = list(self.tape)
        hi = max(x.last for x in recent)
        lo = min(x.last for x in recent)
        if hi <= 0 or lo <= 0:
            return False

        # Must have flushed at least 6.5% from recent high
        if ((hi - lo) / hi) < 0.065:
            return False

        last_lo_ts = max(x.ts for x in recent if x.last <= lo + 1e-9)
        age_of_low = now - last_lo_ts

        # Wait for at least 3.0s at/near the low, then require a hook up (current tick above low)
        # without chasing past 4.5% above the low
        hooked_up = (t.last > lo * 1.008) and (t.last <= lo * 1.045)
        return age_of_low >= 3.0 and hooked_up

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
        elif pnl < -0.01:
            self.daily_losses += 1
            self.last_loss_ts = t.ts
            self.tape.clear()

        self._save_state()
        print(
            f"[EXIT:{reason}] {lot.symbol} in={lot.entry_price:.2f} out={sell_px:.2f} "
            f"pnl={pnl:+.2f} | day={self.realized_pnl:+.2f} losses={self.daily_losses}/{MAX_DAILY_LOSSES} wins={self.slices_won}"
        )

    def run(self) -> None:
        print(
            f"Starting Alpaca Hands-Off Scalper | Paper={PAPER_MODE} | Underlying={UNDERLYING} | "
            f"MaxLosses={MAX_DAILY_LOSSES} | LossCooldown={int(LOSS_COOLDOWN_SEC)}s"
        )
        self._save_state()

        while True:
            t0 = time.monotonic()
            try:
                now = time.monotonic()

                if self.realized_pnl <= -abs(DAILY_MAX_LOSS) or self.daily_losses >= MAX_DAILY_LOSSES:
                    self._save_state()
                    print(
                        f"[STOP] Daily limit reached (pnl={self.realized_pnl:+.2f}, "
                        f"losses={self.daily_losses}/{MAX_DAILY_LOSSES}). Sleeping 60s..."
                    )
                    time.sleep(60.0)
                    continue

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

                # 1. Check pending limit buy order
                if self.pending_buy_id and self.pending_buy_px is not None:
                    order = self.trading.get_order_by_id(self.pending_buy_id)
                    status = str(getattr(order, "status", "")).lower()
                    if "filled" in status:
                        fill_px = float(getattr(order, "filled_avg_price", None) or self.pending_buy_px)
                        self.lot = Lot(self.symbol, self.active_side.value, QTY, fill_px, now, fill_px)
                        print(f"[FILLED] {self.symbol} qty={QTY} @ {fill_px:.2f}")
                        self.pending_buy_id = None
                        self.pending_buy_px = None
                        self._save_state()
                    elif (now - self.pending_buy_ts) > 20.0:
                        self._cancel_safe(self.pending_buy_id)
                        self.pending_buy_id = None
                        self.pending_buy_px = None

                # 2. Manage active trade (Green Ratchet + Hard Stop + Stall/Timeout)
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

                # 3. Flat: stage limit buy only inside 09:45-15:30 ET, after cooldowns, on a confirmed hook
                else:
                    in_loss_cooldown = self.last_loss_ts > 0 and (now - self.last_loss_ts) < LOSS_COOLDOWN_SEC
                    in_win_cooldown = (now - self.last_exit_ts) < WIN_COOLDOWN_SEC

                    if (
                        self._in_entry_window()
                        and not in_loss_cooldown
                        and not in_win_cooldown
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
