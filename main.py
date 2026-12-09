import json
import os
import time
from collections import deque
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

from alpaca.data.historical.option import OptionHistoricalDataClient
from alpaca.data.historical.stock import StockHistoricalDataClient
from alpaca.data.requests import (
    OptionLatestQuoteRequest,
    OptionSnapshotRequest,
    StockBarsRequest,
    StockLatestTradeRequest,
)
from alpaca.data.timeframe import TimeFrame
from alpaca.trading.client import TradingClient
from alpaca.trading.enums import AssetStatus, ContractType, OrderSide, QueryOrderStatus, TimeInForce
from alpaca.trading.requests import GetOptionContractsRequest, GetOrdersRequest, LimitOrderRequest


# ==========================================
# CAPITAL-PRESERVATION SNIPER SETTINGS
# ==========================================
PAPER_MODE = True            # Keep True while validating live forward edge
UNDERLYING = "SPY"           # SPY 0DTE / 1DTE
QTY = 1                      # 1 contract per sniper shot
SLICE_ARM_PCT = 0.06         # Arm green ratchet early at +6%
BASE_LOCK_PCT = 0.02         # Immediately lock +2% floor once armed
DIP_LIMIT_PCT = 0.04         # Resting limit 4% below current bid
HARD_STOP_PCT = 0.10         # Tight -10% max loss per trade (live to fight again)
DAILY_MAX_LOSS = 120.0       # Hard daily loss circuit breaker (-$120)
MAX_CONSEC_LOSSES = 3        # Pause 10m if 3 losses hit in a row
LOSS_COOLDOWN_SEC = 90.0     # 90s reset after a single loss
STREAK_COOLDOWN_SEC = 600.0  # 10m reset after 3 consecutive losses
WIN_COOLDOWN_SEC = 20.0      # 20s breather after a win
MAX_SPREAD = 0.03            # Strict $0.03 max bid-ask spread
ENTRY_START_ET = (9, 45)     # Skip chaotic open
ENTRY_CUTOFF_ET = (15, 30)   # Hard 3:30 PM ET cutoff

STATE_FILE = Path("bot_state.json")
JOURNAL_FILE = Path("trade_journal.json")
TELEMETRY_FILE = Path("telemetry_latest.json")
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
    opened_et: str
    peaked_price: float
    lowest_price: float
    ratchet_floor_pct: Optional[float] = None
    entry_confluence: Optional[dict] = None


class AlpacaSniperBot:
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
        self.pending_confluence: Optional[dict] = None

        self.realized_pnl: float = 0.0
        self.daily_losses: int = 0
        self.consec_losses: int = 0
        self.slices_won: int = 0
        self.last_exit_ts: float = 0.0
        self.last_loss_ts: float = 0.0
        self.last_contract_refresh: float = 0.0
        self.last_seen_px: Optional[float] = None
        self.last_move_ts: float = 0.0

        self._last_flush_pct: float = 0.0
        self._last_hook_pct: float = 0.0
        self._cached_bars_ts: float = 0.0
        self._cached_spy_bars: list[dict] = []

        self._sync_startup_state()

    @staticmethod
    def _tick_px(px: float) -> float:
        return max(0.01, round(px, 2))

    @staticmethod
    def _today_et_str() -> str:
        return datetime.now(ET).strftime("%Y-%m-%d")

    @staticmethod
    def _ema(values: list[float], period: int) -> float:
        if not values:
            return 0.0
        k = 2.0 / (period + 1.0)
        val = values[0]
        for x in values[1:]:
            val = x * k + val * (1.0 - k)
        return val

    @staticmethod
    def _wvf_series(closes: list[float], lows: list[float], lookback: int = 22) -> list[float]:
        out = []
        for i in range(len(closes)):
            start = max(0, i - lookback + 1)
            hi = max(closes[start:i + 1])
            lo = lows[i]
            val = min(100.0, ((hi - lo) / hi) * 18000.0) if hi > 0 else 0.0
            out.append(val)
        return out

    @staticmethod
    def _atr_series(highs: list[float], lows: list[float], closes: list[float], period: int = 14) -> list[float]:
        if len(closes) < 2:
            return []
        trs = [
            max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
            for i in range(1, len(closes))
        ]
        out = []
        for i in range(len(trs)):
            start = max(0, i - period + 1)
            chunk = trs[start:i + 1]
            out.append(sum(chunk) / len(chunk))
        return out

    def _in_entry_window(self) -> bool:
        now_dt = datetime.now(ET)
        now_t = now_dt.time()
        start_t = now_dt.replace(hour=ENTRY_START_ET[0], minute=ENTRY_START_ET[1], second=0, microsecond=0).time()
        cutoff_t = now_dt.replace(hour=ENTRY_CUTOFF_ET[0], minute=ENTRY_CUTOFF_ET[1], second=0, microsecond=0).time()
        return start_t <= now_t <= cutoff_t

    def _save_state(self) -> None:
        payload = {
            "date_et": self._today_et_str(),
            "realized_pnl": round(self.realized_pnl, 2),
            "daily_losses": self.daily_losses,
            "consec_losses": self.consec_losses,
            "slices_won": self.slices_won,
            "active_side": self.active_side.value,
        }
        try:
            STATE_FILE.write_text(json.dumps(payload, indent=2))
        except Exception:
            pass

    def _append_journal(self, record: dict) -> None:
        try:
            existing = json.loads(JOURNAL_FILE.read_text()) if JOURNAL_FILE.exists() else []
            existing.append(record)
            JOURNAL_FILE.write_text(json.dumps(existing[-500:], indent=2))
        except Exception:
            pass
        print(f"[JOURNAL] {json.dumps(record)}")

    def _sync_startup_state(self) -> None:
        today_str = self._today_et_str()
        if STATE_FILE.exists():
            try:
                saved = json.loads(STATE_FILE.read_text())
                if saved.get("date_et") == today_str:
                    self.realized_pnl = float(saved.get("realized_pnl", 0.0))
                    self.daily_losses = int(saved.get("daily_losses", 0))
                    self.consec_losses = int(saved.get("consec_losses", 0))
                    self.slices_won = int(saved.get("slices_won", 0))
                    side_val = str(saved.get("active_side", "call")).lower()
                    self.active_side = ContractType.PUT if side_val == "put" else ContractType.CALL
            except Exception:
                pass

        try:
            start_of_day_et = datetime.now(ET).replace(hour=0, minute=0, second=0, microsecond=0)
            orders = self.trading.get_orders(
                GetOrdersRequest(
                    status=QueryOrderStatus.CLOSED,
                    after=start_of_day_et.astimezone(timezone.utc),
                    limit=200,
                )
            ) or []

            buys_by_sym: dict[str, list[list[float]]] = {}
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
                if len(sym) <= 6:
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
            print(f"[SYNC-WARN] Order sync error: {e}")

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
                        opened_et=datetime.now(ET).strftime("%H:%M:%S"),
                        peaked_price=max(avg_entry, cur_px),
                        lowest_price=min(avg_entry, cur_px),
                    )
                    print(f"[ADOPTED] Open position: {sym} qty={qty} entry={avg_entry:.2f}")
                    break
        except Exception as e:
            print(f"[SYNC-WARN] Position sync error: {e}")

        self._save_state()
        print(
            f"[STARTUP-SYNC] Date={today_str} | DayPnL={self.realized_pnl:+.2f} | "
            f"Wins={self.slices_won} | Losses={self.daily_losses}"
        )

    def _get_spot(self) -> float:
        req = StockLatestTradeRequest(symbol_or_symbols=UNDERLYING)
        res = self.stk_data.get_stock_latest_trade(req)
        return float(res[UNDERLYING].price)

    def _get_spy_1m_bars(self) -> list[dict]:
        now = time.monotonic()
        if self._cached_spy_bars and (now - self._cached_bars_ts) < 12.0:
            return self._cached_spy_bars
        try:
            start_et = datetime.now(ET).replace(hour=9, minute=30, second=0, microsecond=0)
            start_dt = max(datetime.now(timezone.utc) - timedelta(hours=4), start_et.astimezone(timezone.utc))
            req = StockBarsRequest(
                symbol_or_symbols=UNDERLYING,
                timeframe=TimeFrame.Minute,
                start=start_dt,
                limit=390,
            )
            bars = self.stk_data.get_stock_bars(req).data.get(UNDERLYING, [])
            parsed = [
                {"o": float(b.open), "h": float(b.high), "l": float(b.low), "c": float(b.close), "v": float(b.volume)}
                for b in bars
            ]
            if parsed:
                self._cached_spy_bars = parsed
                self._cached_bars_ts = now
        except Exception:
            pass
        return self._cached_spy_bars

    def _evaluate_sniper_confluence(self, tick: Tick) -> tuple[bool, dict]:
        bars = self._get_spy_1m_bars()
        spot = tick.last
        try:
            spot = self._get_spot()
        except Exception:
            pass

        greeks = {"iv": None, "delta": None, "gamma": None, "theta": None}
        if self.symbol:
            try:
                snap = self.opt_data.get_option_snapshot(OptionSnapshotRequest(symbol_or_symbols=self.symbol)).get(self.symbol)
                if snap:
                    if getattr(snap, "implied_volatility", None) is not None:
                        greeks["iv"] = round(float(snap.implied_volatility) * 100.0, 2)
                    g = getattr(snap, "greeks", None)
                    if g:
                        greeks["delta"] = round(float(getattr(g, "delta", 0) or 0), 3)
                        greeks["gamma"] = round(float(getattr(g, "gamma", 0) or 0), 4)
                        greeks["theta"] = round(float(getattr(g, "theta", 0) or 0), 4)
            except Exception:
                pass

        ema_9 = ema_13 = vwap = atr_14 = atr_speed_pct = candle_shrink = vix_fix = 0.0
        vf_roll = atr_roll = both_roll = False
        ema_aligned = False

        if len(bars) >= 16:
            closes = [b["c"] for b in bars]
            highs = [b["h"] for b in bars]
            lows = [b["l"] for b in bars]
            vols = [max(1.0, b["v"]) for b in bars]

            ema_9 = self._ema(closes[-25:], 9)
            ema_13 = self._ema(closes[-25:], 13)
            cum_pv = sum(((bars[i]["h"] + bars[i]["l"] + bars[i]["c"]) / 3.0) * vols[i] for i in range(len(bars)))
            vwap = cum_pv / max(1.0, sum(vols))

            atr_series = self._atr_series(highs, lows, closes, 14)
            atr_14 = atr_series[-1] if atr_series else 0.0
            prev_atr = atr_series[-2] if len(atr_series) >= 2 else atr_14
            atr_speed_pct = ((atr_14 - prev_atr) / prev_atr) * 100.0 if prev_atr > 0 else 0.0
            if len(atr_series) >= 3:
                atr_roll = (atr_series[-1] < atr_series[-2]) and (atr_series[-2] >= atr_series[-3] * 0.995)

            vf_series = self._wvf_series(closes, lows, 22)
            vix_fix = vf_series[-1] if vf_series else 0.0
            if len(vf_series) >= 3:
                vf_roll = (vf_series[-1] < vf_series[-2]) and (vf_series[-2] >= vf_series[-3] * 0.995)

            both_roll = bool(vf_roll and atr_roll)

            rec_b = sum(max(0.005, abs(bars[i]["c"] - bars[i]["o"])) for i in range(len(bars) - 2, len(bars))) / 2.0
            pri_b = sum(max(0.005, abs(bars[i]["c"] - bars[i]["o"])) for i in range(max(0, len(bars) - 6), len(bars) - 2)) / 4.0
            candle_shrink = (rec_b / pri_b) if pri_b > 0 else 1.0

            if self.active_side == ContractType.CALL:
                ema_aligned = (ema_9 >= ema_13) or (spot > vwap) or both_roll
            else:
                ema_aligned = (ema_9 <= ema_13) or (spot < vwap) or both_roll

        # Avoid entering into pure dead-chop (tiny ATR or unaligned trend without rollover)
        sniper_ok = (atr_14 >= 0.25) and (ema_aligned or vix_fix >= 65.0)

        meta = {
            "timestamp_et": datetime.now(ET).strftime("%H:%M:%S"),
            "spy_spot": round(spot, 2),
            "option_mid": round(tick.last, 2),
            "option_spread": round(tick.spread, 3),
            "flush_pct": round(self._last_flush_pct * 100.0, 2),
            "hook_pct": round(self._last_hook_pct * 100.0, 2),
            "ema_9": round(ema_9, 2),
            "ema_13": round(ema_13, 2),
            "vwap": round(vwap, 2),
            "atr_14": round(atr_14, 3),
            "atr_speed_pct": round(atr_speed_pct, 2),
            "candle_shrink": round(candle_shrink, 2),
            "vix_fix": round(vix_fix, 1),
            "vf_atr_rollover": both_roll,
            "iv": greeks["iv"],
            "delta": greeks["delta"],
            "gamma": greeks["gamma"],
            "theta": greeks["theta"],
        }
        try:
            TELEMETRY_FILE.write_text(json.dumps(meta, indent=2))
        except Exception:
            pass
        return sniper_ok, meta

    def _pick_best_contract(self, ctype: ContractType) -> Optional[str]:
        spot = self._get_spot()
        today = datetime.now(ET).date()
        max_exp = today + timedelta(days=1)

        req = GetOptionContractsRequest(
            underlying_symbols=[UNDERLYING],
            status=AssetStatus.ACTIVE,
            expiration_date_gte=today,
            expiration_date_lte=max_exp,
            type=ctype,
            strike_price_gte=str(round(spot - 2, 2)),
            strike_price_lte=str(round(spot + 2, 2)),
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
            if 0.80 <= mid <= 2.40 and spread <= MAX_SPREAD:
                score = spread + abs(mid - 1.40) * 0.02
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
        while self.tape and (now - self.tape[0].ts) > 45.0:
            self.tape.popleft()
        if len(self.tape) < 8:
            return False

        recent = list(self.tape)
        hi = max(x.last for x in recent)
        lo = min(x.last for x in recent)
        if hi <= 0 or lo <= 0:
            return False

        flush_pct = (hi - lo) / hi
        if flush_pct < 0.07:
            return False

        last_lo_ts = max(x.ts for x in recent if x.last <= lo + 1e-9)
        age_of_low = now - last_lo_ts
        hook_pct = (t.last - lo) / lo

        if age_of_low >= 3.5 and (0.010 < hook_pct <= 0.042):
            self._last_flush_pct = flush_pct
            self._last_hook_pct = hook_pct
            return True
        return False

    def _ratchet_floor(self, peak_gain: float) -> Optional[float]:
        if peak_gain < SLICE_ARM_PCT:
            return None
        steps = int((peak_gain - SLICE_ARM_PCT) // 0.04)
        floor = BASE_LOCK_PCT + steps * 0.035
        return min(floor, peak_gain - 0.015)

    def _close_position(self, t: Tick, reason: str) -> None:
        if not self.lot:
            return
        lot = self.lot
        self.lot = None
        sell_px = self._tick_px(t.bid - 0.01)
        order_id = self._submit_limit(lot.symbol, OrderSide.SELL, lot.qty, sell_px)

        actual_exit_px = sell_px
        for _ in range(5):
            time.sleep(0.25)
            try:
                ord_obj = self.trading.get_order_by_id(order_id)
                if getattr(ord_obj, "filled_avg_price", None):
                    actual_exit_px = float(ord_obj.filled_avg_price)
                    break
            except Exception:
                pass

        pnl = (actual_exit_px - lot.entry_price) * lot.qty * 100.0
        self.realized_pnl += pnl
        self.last_exit_ts = t.ts
        peak_pct = round(((lot.peaked_price - lot.entry_price) / lot.entry_price) * 100.0, 2)
        mae_pct = round(((lot.lowest_price - lot.entry_price) / lot.entry_price) * 100.0, 2)

        if pnl > 0:
            self.slices_won += 1
            self.consec_losses = 0
            self.active_side = ContractType.PUT if self.active_side == ContractType.CALL else ContractType.CALL
            self.symbol = None
            self.tape.clear()
        elif pnl < -0.01:
            self.daily_losses += 1
            self.consec_losses += 1
            self.last_loss_ts = t.ts
            self.active_side = ContractType.PUT if self.active_side == ContractType.CALL else ContractType.CALL
            self.symbol = None
            self.tape.clear()

        self._save_state()
        self._append_journal({
            "date_et": self._today_et_str(),
            "symbol": lot.symbol,
            "side": lot.side_label,
            "opened_et": lot.opened_et,
            "closed_et": datetime.now(ET).strftime("%H:%M:%S"),
            "hold_sec": round(t.ts - lot.opened_ts, 1),
            "entry_px": round(lot.entry_price, 2),
            "exit_px": round(actual_exit_px, 2),
            "peak_gain_pct": peak_pct,
            "max_drawdown_pct": mae_pct,
            "pnl": round(pnl, 2),
            "outcome": "WIN" if pnl > 0 else "LOSS",
            "exit_reason": reason,
            "confluence": lot.entry_confluence or {},
        })
        print(
            f"[EXIT:{reason}] {lot.symbol} in={lot.entry_price:.2f} out={actual_exit_px:.2f} "
            f"pnl={pnl:+.2f} | day={self.realized_pnl:+.2f} W={self.slices_won} L={self.daily_losses}"
        )

    def run(self) -> None:
        print(
            f"Starting Capital-Preservation Sniper | Paper={PAPER_MODE} | "
            f"Stop=-{int(HARD_STOP_PCT*100)}% | Arm=+{int(SLICE_ARM_PCT*100)}% | DayCap=-${int(DAILY_MAX_LOSS)}"
        )
        self._save_state()

        while True:
            t0 = time.monotonic()
            try:
                now = time.monotonic()

                if self.realized_pnl <= -abs(DAILY_MAX_LOSS):
                    self._save_state()
                    print(f"[PROTECT] Daily loss cap hit ({self.realized_pnl:+.2f}). Standing down 60s...")
                    time.sleep(60.0)
                    continue

                if not self.lot and not self.pending_buy_id:
                    if not self.symbol or (now - self.last_contract_refresh) > 90.0:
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

                if self.pending_buy_id and self.pending_buy_px is not None:
                    order = self.trading.get_order_by_id(self.pending_buy_id)
                    status = str(getattr(order, "status", "")).lower()
                    if "filled" in status:
                        fill_px = float(getattr(order, "filled_avg_price", None) or self.pending_buy_px)
                        self.lot = Lot(
                            symbol=self.symbol,
                            side_label=self.active_side.value.upper(),
                            qty=QTY,
                            entry_price=fill_px,
                            opened_ts=now,
                            opened_et=datetime.now(ET).strftime("%H:%M:%S"),
                            peaked_price=fill_px,
                            lowest_price=fill_px,
                            entry_confluence=self.pending_confluence,
                        )
                        print(f"[FILLED] {self.symbol} @ {fill_px:.2f}")
                        self.pending_buy_id = None
                        self.pending_buy_px = None
                        self.pending_confluence = None
                        self._save_state()
                    elif (now - self.pending_buy_ts) > 15.0:
                        self._cancel_safe(self.pending_buy_id)
                        self.pending_buy_id = None
                        self.pending_buy_px = None
                        self.pending_confluence = None

                elif self.lot:
                    self.lot.peaked_price = max(self.lot.peaked_price, tick.last)
                    self.lot.lowest_price = min(self.lot.lowest_price, tick.bid)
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
                    elif (self.lot.peaked_price > self.lot.entry_price and frozen_sec >= 2.0) or (now - self.lot.opened_ts) >= 65.0:
                        self._close_position(tick, "stall_or_timeout")

                else:
                    req_cd = STREAK_COOLDOWN_SEC if self.consec_losses >= MAX_CONSEC_LOSSES else LOSS_COOLDOWN_SEC
                    in_loss_cd = self.last_loss_ts > 0 and (now - self.last_loss_ts) < req_cd
                    in_win_cd = (now - self.last_exit_ts) < WIN_COOLDOWN_SEC

                    if (
                        self._in_entry_window()
                        and not in_loss_cd
                        and not in_win_cd
                        and tick.spread <= MAX_SPREAD
                        and self._detect_flush_stall(tick, now)
                    ):
                        sniper_ok, meta = self._evaluate_sniper_confluence(tick)
                        if sniper_ok:
                            buy_px = self._tick_px(tick.bid * (1.0 - DIP_LIMIT_PCT))
                            self.pending_buy_px = buy_px
                            self.pending_buy_ts = now
                            self.pending_confluence = meta
                            self.pending_buy_id = self._submit_limit(self.symbol, OrderSide.BUY, QTY, buy_px)
                            print(f"[SNIPER-STAGED] {self.symbol} @ {buy_px:.2f} (bid={tick.bid:.2f})")

            except Exception as e:
                print(f"[WARN] {e}")
                time.sleep(1.0)

            time.sleep(max(0.05, 0.45 - (time.monotonic() - t0)))


if __name__ == "__main__":
    bot = AlpacaSniperBot(
        api_key=os.environ["APCA_API_KEY_ID"],
        secret_key=os.environ["APCA_API_SECRET_KEY"],
        paper=PAPER_MODE,
    )
    bot.run()
