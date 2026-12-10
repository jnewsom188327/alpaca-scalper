import json
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from ib_insync import IB, Index, Option

IB_HOST = "127.0.0.1"
IB_PORT = 7496
CLIENT_ID = 17
SPX_FEED_FILE = Path("spx_feed.json")
ET = ZoneInfo("America/New_York")

ib = IB()
ib.connect(IB_HOST, IB_PORT, clientId=CLIENT_ID)

spx = Index("SPX", "CBOE", "USD")
ib.qualifyContracts(spx)
spx_ticker = ib.reqMktData(spx, "", False, False)

print("Connected to TWS (7496) — streaming SPX spot & SPXW 0DTE 1m volume...")

last_hist_ts = 0.0
c_vol = 0
p_vol = 0
total_1m = 0
rvol = 0.0
atm_strike = 0

while True:
    try:
        ib.sleep(3)
        spot = float(spx_ticker.marketPrice() or spx_ticker.last or spx_ticker.close or 0)
        if spot <= 0:
            continue

        now_m = time.monotonic()
        # Poll 1m option bars every 16 seconds to stay safely inside IBKR pacing rules
        if (now_m - last_hist_ts) >= 16.0:
            today_str = datetime.now(ET).strftime("%Y%m%d")
            atm_strike = round(spot / 5.0) * 5
            call_opt = Option("SPX", today_str, atm_strike, "C", "SMART", tradingClass="SPXW")
            put_opt = Option("SPX", today_str, atm_strike, "P", "SMART", tradingClass="SPXW")
            ib.qualifyContracts(call_opt, put_opt)

            c_bars = ib.reqHistoricalData(call_opt, "", "900 S", "1 min", "TRADES", useRTH=True)
            p_bars = ib.reqHistoricalData(put_opt, "", "900 S", "1 min", "TRADES", useRTH=True)

            c_vol = int(c_bars[-1].volume) if c_bars else 0
            p_vol = int(p_bars[-1].volume) if p_bars else 0
            hist_vols = [int(b.volume) for b in (c_bars[:-1] + p_bars[:-1])]
            avg_bar_pair = (sum(hist_vols) / max(1, len(c_bars[:-1]))) if len(c_bars) > 1 else 1.0
            total_1m = c_vol + p_vol
            rvol = round(total_1m / max(1.0, avg_bar_pair), 2)
            last_hist_ts = now_m

        payload = {
            "updated_et": datetime.now(ET).strftime("%H:%M:%S"),
            "spx_spot": round(spot, 2),
            "atm_spxw_strike": atm_strike,
            "spxw_call_vol_1m": c_vol,
            "spxw_put_vol_1m": p_vol,
            "spxw_total_vol_1m": total_1m,
            "spxw_rvol": rvol,
            "spxw_spike_flag": rvol >= 1.8,
        }
        SPX_FEED_FILE.write_text(json.dumps(payload, indent=2))
        print(f"[SPXW] spot={spot:.2f} strike={atm_strike} 1mVol={total_1m} ({rvol}x)")
    except Exception as e:
        print(f"[SPXW-WARN] {e}")
        time.sleep(2)
