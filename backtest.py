import os
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from alpaca.data.historical.stock import StockHistoricalDataClient
from alpaca.data.requests import StockBarsRequest
from alpaca.data.timeframe import TimeFrame

ET = ZoneInfo("America/New_York")

# ==========================================
# BACKTEST PARAMETERS (Matches main.py)
# ==========================================
DAYS_BACK = 5                 # Last 5 trading days of 1m SPY bars
HARD_STOP_PCT = 0.10          # -10% option hard stop
RATCHET_ARM_PCT = 0.06        # +6% option ratchet arm
BASE_LOCK_PCT = 0.02          # +2% locked green floor once armed
OPT_LEVERAGE_DELTA = 0.45     # ~ATM/1-OTM 0DTE delta proxy
OPT_AVG_PRICE = 1.40          # ~$140/contract reference
MAX_HOLD_BARS = 5             # ~5m max hold on 1m bars


def calc_ema(vals: list[float], period: int) -> list[float]:
    k = 2.0 / (period + 1.0)
    out = [vals[0]]
    for x in vals[1:]:
        out.append(x * k + out[-1] * (1.0 - k))
    return out


def calc_atr(highs: list[float], lows: list[float], closes: list[float], period: int = 14) -> list[float]:
    trs = [highs[0] - lows[0]]
    for i in range(1, len(closes)):
        trs.append(max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1])))
    return [sum(trs[max(0, i - period + 1):i + 1]) / len(trs[max(0, i - period + 1):i + 1]) for i in range(len(trs))]


def calc_vix_fix(closes: list[float], lows: list[float], lookback: int = 22) -> list[float]:
    out = []
    for i in range(len(closes)):
        hi = max(closes[max(0, i - lookback + 1):i + 1])
        out.append(min(100.0, ((hi - lows[i]) / hi) * 18000.0) if hi > 0 else 0.0)
    return out


def run_backtest():
    client = StockHistoricalDataClient(os.environ["APCA_API_KEY_ID"], os.environ["APCA_API_SECRET_KEY"])
    start_dt = datetime.now(timezone.utc) - timedelta(days=DAYS_BACK + 2)
    req = StockBarsRequest(symbol_or_symbols="SPY", timeframe=TimeFrame.Minute, start=start_dt, limit=3000)
    bars = client.get_stock_bars(req).data.get("SPY", [])
    if len(bars) < 60:
        print("Not enough 1m SPY bars returned.")
        return

    times = [b.timestamp.astimezone(ET) for b in bars]
    opens = [float(b.open) for b in bars]
    highs = [float(b.high) for b in bars]
    lows = [float(b.low) for b in bars]
    closes = [float(b.close) for b in bars]
    vols = [max(1.0, float(b.volume)) for b in bars]

    e9 = calc_ema(closes, 9)
    e13 = calc_ema(closes, 13)
    e21 = calc_ema(closes, 21)
    atr = calc_atr(highs, lows, closes, 14)
    vf = calc_vix_fix(closes, lows, 22)

    # Intraday resetting VWAP
    vwap = []
    cur_day = None
    cum_pv = cum_v = 0.0
    for i in range(len(bars)):
        d = times[i].date()
        if d != cur_day:
            cur_day = d
            cum_pv = cum_v = 0.0
        tp = (highs[i] + lows[i] + closes[i]) / 3.0
        cum_pv += tp * vols[i]
        cum_v += vols[i]
        vwap.append(cum_pv / cum_v)

    buckets = {
        "ALL_HOOKS": [],
        "VF_ATR_ROLLOVER": [],
        "CANDLE_SHRINK_LT_0.5": [],
        "EMA_9_13_ALIGNED": [],
        "VWAP_BOUNCE": [],
    }

    i = 25
    while i < len(bars) - MAX_HOLD_BARS - 1:
        t = times[i]
        if not ((9, 45) <= (t.hour, t.minute) <= (15, 30)):
            i += 1
            continue

        # Post-flush hook detection on 1m SPY
        recent_hi = max(highs[i - 4:i])
        recent_lo = min(lows[i - 3:i + 1])
        flush = recent_hi - recent_lo
        hook_up = closes[i] > opens[i] and lows[i] > lows[i - 1] and flush >= max(0.35, atr[i] * 0.85)
        hook_dn = closes[i] < opens[i] and highs[i] < highs[i - 1] and (max(highs[i - 3:i + 1]) - min(lows[i - 4:i])) >= max(0.35, atr[i] * 0.85)

        if not (hook_up or hook_dn):
            i += 1
            continue

        side = "CALL" if hook_up else "PUT"
        vf_roll = (vf[i] < vf[i - 1]) and (vf[i - 1] >= vf[i - 2] * 0.995)
        atr_roll = (atr[i] < atr[i - 1]) and (atr[i - 1] >= atr[i - 2] * 0.995)
        rec_b = sum(abs(closes[k] - opens[k]) for k in range(i - 1, i + 1)) / 2.0
        pri_b = sum(max(0.01, abs(closes[k] - opens[k])) for k in range(i - 5, i - 1)) / 4.0
        shrink = rec_b / pri_b if pri_b > 0 else 1.0

        ema_ok = (e9[i] >= e13[i] and e13[i] >= e21[i]) if side == "CALL" else (e9[i] <= e13[i] and e13[i] <= e21[i])
        vwap_ok = (closes[i] > vwap[i] and lows[i - 1] <= vwap[i - 1]) if side == "CALL" else (closes[i] < vwap[i] and highs[i - 1] >= vwap[i - 1])

        # Simulate option P&L over next MAX_HOLD_BARS
        entry_spot = closes[i]
        peak_opt_ret = 0.0
        exit_opt_ret = 0.0
        ratchet_floor = None

        for step in range(1, MAX_HOLD_BARS + 1):
            j = i + step
            fav_move = (highs[j] - entry_spot) if side == "CALL" else (entry_spot - lows[j])
            adv_move = (entry_spot - lows[j]) if side == "CALL" else (highs[j] - entry_spot)
            close_move = (closes[j] - entry_spot) if side == "CALL" else (entry_spot - closes[j])

            fav_ret = (fav_move * OPT_LEVERAGE_DELTA) / OPT_AVG_PRICE
            adv_ret = (adv_move * OPT_LEVERAGE_DELTA) / OPT_AVG_PRICE
            close_ret = (close_move * OPT_LEVERAGE_DELTA) / OPT_AVG_PRICE

            if adv_ret >= HARD_STOP_PCT and peak_opt_ret < RATCHET_ARM_PCT:
                exit_opt_ret = -HARD_STOP_PCT
                break

            peak_opt_ret = max(peak_opt_ret, fav_ret)
            if peak_opt_ret >= RATCHET_ARM_PCT:
                steps_up = int((peak_opt_ret - RATCHET_ARM_PCT) // 0.04)
                ratchet_floor = max(ratchet_floor or BASE_LOCK_PCT, BASE_LOCK_PCT + steps_up * 0.035)
                if close_ret <= ratchet_floor:
                    exit_opt_ret = ratchet_floor
                    break

            exit_opt_ret = close_ret

        pnl_dollars = round(exit_opt_ret * OPT_AVG_PRICE * 100.0, 2)
        buckets["ALL_HOOKS"].append(pnl_dollars)
        if vf_roll and atr_roll:
            buckets["VF_ATR_ROLLOVER"].append(pnl_dollars)
        if shrink < 0.50:
            buckets["CANDLE_SHRINK_LT_0.5"].append(pnl_dollars)
        if ema_ok:
            buckets["EMA_9_13_ALIGNED"].append(pnl_dollars)
        if vwap_ok:
            buckets["VWAP_BOUNCE"].append(pnl_dollars)

        i += 2  # Cooldown 2 bars after each simulated rep

    print(f"\n=== 1M SPY SCALP BACKTEST ({DAYS_BACK} DAYS | -10% STOP / +6% ARM | 9:45-15:30 ET) ===")
    for name, pnls in buckets.items():
        if not pnls:
            print(f"{name:22s} | Trades:   0")
            continue
        wins = [x for x in pnls if x > 0]
        losses = [x for x in pnls if x <= 0]
        wr = (len(wins) / len(pnls)) * 100.0
        avg_w = sum(wins) / len(wins) if wins else 0.0
        avg_l = sum(losses) / len(losses) if losses else 0.0
        print(
            f"{name:22s} | Trades: {len(pnls):3d} | Win%: {wr:5.1f}% | "
            f"Net: ${sum(pnls):+7.2f} | AvgW: ${avg_w:+6.2f} | AvgL: ${avg_l:+6.2f}"
        )


if __name__ == "__main__":
    run_backtest()
