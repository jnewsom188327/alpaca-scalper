<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>SPY 0DTE Analytics & Sniper Lab</title>
  <script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.3/dist/chart.umd.min.js"></script>
  <style>
    :root {
      --bg: #070a10;
      --bg-elev: #0e1420;
      --card: rgba(17, 24, 39, 0.78);
      --border: rgba(56, 74, 108, 0.35);
      --text: #f0f6fc;
      --muted: #8b9bb4;
      --green: #10b981;
      --green-soft: rgba(16, 185, 129, 0.16);
      --red: #f43f5e;
      --red-soft: rgba(244, 63, 94, 0.16);
      --blue: #38bdf8;
      --purple: #a78bfa;
      --amber: #f59e0b;
    }
    * { box-sizing: border-box; margin: 0; padding: 0; font-family: "Inter", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
    body {
      background: radial-gradient(circle at 15% 10%, #101b33 0%, var(--bg) 45%, #05070c 100%);
      color: var(--text);
      padding: 18px;
      max-width: 1180px;
      margin: 0 auto;
      min-height: 100vh;
    }
    header {
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 18px;
      flex-wrap: wrap;
      gap: 12px;
    }
    .title-wrap h1 {
      font-size: 1.35rem;
      font-weight: 800;
      letter-spacing: -0.3px;
      background: linear-gradient(90deg, #f8fafc, #38bdf8, #a78bfa);
      -webkit-background-clip: text;
      -webkit-text-fill-color: transparent;
    }
    .title-wrap p { font-size: 0.78rem; color: var(--muted); margin-top: 2px; }
    .pill {
      font-size: 0.74rem;
      font-weight: 600;
      padding: 6px 12px;
      border-radius: 999px;
      background: var(--green-soft);
      color: var(--green);
      border: 1px solid rgba(16, 185, 129, 0.35);
      backdrop-filter: blur(8px);
    }
    .config-bar {
      display: flex;
      gap: 10px;
      flex-wrap: wrap;
      margin-bottom: 18px;
      background: var(--card);
      border: 1px solid var(--border);
      padding: 12px;
      border-radius: 14px;
      backdrop-filter: blur(12px);
    }
    input {
      background: rgba(7, 10, 16, 0.85);
      border: 1px solid var(--border);
      color: var(--text);
      padding: 9px 12px;
      border-radius: 8px;
      font-size: 0.85rem;
      flex: 1;
      min-width: 170px;
      outline: none;
    }
    input:focus { border-color: var(--blue); }
    button {
      background: linear-gradient(135deg, #38bdf8, #818cf8);
      color: #060911;
      border: none;
      padding: 9px 16px;
      border-radius: 8px;
      font-weight: 700;
      cursor: pointer;
      font-size: 0.85rem;
      transition: opacity 0.15s ease;
    }
    button:hover { opacity: 0.9; }
    .kpi-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(175px, 1fr));
      gap: 12px;
      margin-bottom: 18px;
    }
    .card {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 16px;
      backdrop-filter: blur(12px);
      box-shadow: 0 10px 30px rgba(0, 0, 0, 0.25);
    }
    .kpi-label { font-size: 0.72rem; color: var(--muted); text-transform: uppercase; letter-spacing: 0.6px; margin-bottom: 6px; }
    .kpi-val { font-size: 1.5rem; font-weight: 800; letter-spacing: -0.4px; }
    .kpi-sub { font-size: 0.74rem; color: var(--muted); margin-top: 4px; }
    .pos { color: var(--green); }
    .neg { color: var(--red); }
    .charts-main {
      display: grid;
      grid-template-columns: 1.55fr 1fr;
      gap: 14px;
      margin-bottom: 14px;
    }
    .charts-sub {
      display: grid;
      grid-template-columns: 1.3fr 0.7fr;
      gap: 14px;
      margin-bottom: 18px;
    }
    @media (max-width: 860px) {
      .charts-main, .charts-sub { grid-template-columns: 1fr; }
    }
    .chart-header {
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 10px;
    }
    .chart-title { font-size: 0.85rem; font-weight: 700; text-transform: uppercase; letter-spacing: 0.5px; color: #cbd5e1; }
    .chart-hint { font-size: 0.72rem; color: var(--muted); }
    .canvas-box { position: relative; height: 245px; width: 100%; }
    .canvas-box-sm { position: relative; height: 215px; width: 100%; }
    .tables-grid {
      display: grid;
      grid-template-columns: 1fr;
      gap: 14px;
    }
    table { width: 100%; border-collapse: collapse; font-size: 0.83rem; }
    th, td { text-align: left; padding: 10px 8px; border-bottom: 1px solid rgba(56, 74, 108, 0.22); }
    th { color: var(--muted); font-weight: 600; font-size: 0.72rem; text-transform: uppercase; letter-spacing: 0.4px; }
    .tag {
      display: inline-block;
      padding: 2px 8px;
      border-radius: 6px;
      font-size: 0.72rem;
      font-weight: 700;
    }
    .tag-win { background: var(--green-soft); color: var(--green); }
    .tag-loss { background: var(--red-soft); color: var(--red); }
    .tag-call { background: rgba(56, 189, 248, 0.16); color: var(--blue); }
    .tag-put { background: rgba(167, 139, 250, 0.16); color: var(--purple); }
  </style>
</head>
<body>
  <header>
    <div class="title-wrap">
      <h1>SPY 0DTE Sniper &amp; Edge Lab</h1>
      <p>Live Paper Telemetry • Visual Trade Attribution • Post-Flush Hook Tracker</p>
    </div>
    <span class="pill" id="statusBadge">PAPER • READY</span>
  </header>

  <div class="config-bar">
    <input type="text" id="apiKey" placeholder="Alpaca Paper Key ID (PK...)" autocomplete="off" autocapitalize="none" spellcheck="false" />
    <input type="text" id="apiSecret" placeholder="Alpaca Paper Secret Key" autocomplete="off" autocapitalize="none" spellcheck="false" style="-webkit-text-security: disc;" />
    <button onclick="saveKeys()">Save &amp; Sync</button>
  </div>

  <div class="kpi-grid">
    <div class="card">
      <div class="kpi-label">SPY Spot</div>
      <div class="kpi-val" id="spySpot">--</div>
      <div class="kpi-sub" id="spyRange">Intraday range --</div>
    </div>
    <div class="card">
      <div class="kpi-label">Today Net P&amp;L</div>
      <div class="kpi-val" id="dayPnl">--</div>
      <div class="kpi-sub" id="realizedSub">Realized round-trips: --</div>
    </div>
    <div class="card">
      <div class="kpi-label">Loss Guardrail</div>
      <div class="kpi-val" id="lossCount">--</div>
      <div class="kpi-sub">Max 2 losses • 15m cooldown</div>
    </div>
    <div class="card">
      <div class="kpi-label">Win Rate / Avg Win</div>
      <div class="kpi-val" id="winRateVal">--</div>
      <div class="kpi-sub" id="avgWinLoss">Avg W: -- | Avg L: --</div>
    </div>
    <div class="card">
      <div class="kpi-label">Account Equity</div>
      <div class="kpi-val" id="equity">--</div>
      <div class="kpi-sub" id="buyingPower">Options BP: --</div>
    </div>
  </div>

  <!-- Row 1: SPY Price Action + Cumulative P&L Curve -->
  <div class="charts-main">
    <div class="card">
      <div class="chart-header">
        <span class="chart-title">1m SPY Price Action &amp; Sniper Entries</span>
        <span class="chart-hint">Green ▲ = Call Entry • Purple ▼ = Put Entry</span>
      </div>
      <div class="canvas-box"><canvas id="spyChart"></canvas></div>
    </div>
    <div class="card">
      <div class="chart-header">
        <span class="chart-title">Cumulative Realized P&amp;L Curve</span>
        <span class="chart-hint">Trade-by-trade trajectory</span>
      </div>
      <div class="canvas-box"><canvas id="pnlChart"></canvas></div>
    </div>
  </div>

  <!-- Row 2: Session Window / Side Edge Bar Chart + Win/Loss Donut -->
  <div class="charts-sub">
    <div class="card">
      <div class="chart-header">
        <span class="chart-title">Edge Breakdown: Calls vs Puts &amp; Session Windows</span>
        <span class="chart-hint">Where your edge is printing</span>
      </div>
      <div class="canvas-box-sm"><canvas id="edgeBarChart"></canvas></div>
    </div>
    <div class="card">
      <div class="chart-header">
        <span class="chart-title">Outcome Distribution</span>
        <span class="chart-hint">Wins vs Losses</span>
      </div>
      <div class="canvas-box-sm"><canvas id="donutChart"></canvas></div>
    </div>
  </div>

  <!-- Tables: Open Positions + Paired Round-Trip Attribution -->
  <div class="tables-grid">
    <div class="card">
      <div class="chart-header">
        <span class="chart-title">Live Open Position</span>
        <span class="chart-hint">Active contract management</span>
      </div>
      <table>
        <thead>
          <tr><th>Contract</th><th>Qty</th><th>Entry</th><th>Current</th><th>Unrealized</th></tr>
        </thead>
        <tbody id="positionsBody">
          <tr><td colspan="5" style="color: var(--muted);">Connect API keys to load live position...</td></tr>
        </tbody>
      </table>
    </div>

    <div class="card">
      <div class="chart-header">
        <span class="chart-title">Completed Round-Trip Attribution Log</span>
        <span class="chart-hint">Paired entries &amp; exits for pattern review</span>
      </div>
      <table>
        <thead>
          <tr><th>Entry (ET)</th><th>Exit (ET)</th><th>Hold</th><th>Type</th><th>Contract</th><th>In → Out</th><th>Return</th><th>Net P&amp;L</th></tr>
        </thead>
        <tbody id="tripsBody">
          <tr><td colspan="8" style="color: var(--muted);">No completed round-trips loaded yet...</td></tr>
        </tbody>
      </table>
    </div>
  </div>

  <script>
    const TRADE_BASE = "https://paper-api.alpaca.markets/v2";
    const DATA_BASE = "https://data.alpaca.markets/v2";

    let spyChart, pnlChart, edgeBarChart, donutChart;

    function loadKeys() {
      document.getElementById("apiKey").value = localStorage.getItem("apca_key") || "";
      document.getElementById("apiSecret").value = localStorage.getItem("apca_secret") || "";
    }

    function getSavedKeys() {
      return {
        k: localStorage.getItem("apca_key") || "",
        s: localStorage.getItem("apca_secret") || ""
      };
    }

    function saveKeys() {
      localStorage.setItem("apca_key", document.getElementById("apiKey").value.trim());
      localStorage.setItem("apca_secret", document.getElementById("apiSecret").value.trim());
      refreshDashboard();
    }

    function fmtMoney(v) {
      const n = Number(v || 0);
      return (n >= 0 ? "+$" : "-$") + Math.abs(n).toFixed(2);
    }

    async function alpacaGet(url, k, s) {
      const res = await fetch(url, {
        headers: { "APCA-API-KEY-ID": k, "APCA-API-SECRET-KEY": s }
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      return res.json();
    }

    function buildRoundTrips(fills) {
      const todayEt = new Date().toLocaleDateString("en-CA", { timeZone: "America/New_York" });
      const optFills = (fills || [])
        .filter(f => (f.symbol || "").length > 6)
        .sort((a, b) => new Date(a.transaction_time) - new Date(b.transaction_time));

      const openLots = {};
      const trips = [];

      for (const f of optFills) {
        const sym = f.symbol;
        const qty = Number(f.qty);
        const px = Number(f.price);
        const ts = new Date(f.transaction_time);
        const dateEt = ts.toLocaleDateString("en-CA", { timeZone: "America/New_York" });

        if (f.side === "buy") {
          openLots[sym] = openLots[sym] || [];
          openLots[sym].push({ qty, px, ts, dateEt });
        } else if (f.side === "sell" && openLots[sym]?.length) {
          let rem = qty;
          while (rem > 0 && openLots[sym].length) {
            const lot = openLots[sym][0];
            const matched = Math.min(rem, lot.qty);
            const pnl = (px - lot.px) * matched * 100;
            const retPct = lot.px > 0 ? ((px - lot.px) / lot.px) * 100 : 0;
            const holdSec = Math.max(1, Math.round((ts - lot.ts) / 1000));
            const optType = sym.slice(-9).includes("P") ? "PUT" : "CALL";

            trips.push({
              symbol: sym,
              optType,
              qty: matched,
              entryPx: lot.px,
              exitPx: px,
              entryTs: lot.ts,
              exitTs: ts,
              dateEt,
              isToday: dateEt === todayEt,
              holdSec,
              pnl,
              retPct
            });

            lot.qty -= matched;
            rem -= matched;
            if (lot.qty <= 0) openLots[sym].shift();
          }
        }
      }
      return trips;
    }

    function initCharts() {
      Chart.defaults.color = "#8b9bb4";
      Chart.defaults.borderColor = "rgba(56, 74, 108, 0.22)";

      const ctxSpy = document.getElementById("spyChart").getContext("2d");
      spyChart = new Chart(ctxSpy, {
        type: "line",
        data: {
          labels: [],
          datasets: [
            {
              label: "SPY 1m Close",
              data: [],
              borderColor: "#38bdf8",
              backgroundColor: "rgba(56, 189, 248, 0.10)",
              borderWidth: 2,
              pointRadius: 0,
              fill: true,
              tension: 0.25
            },
            {
              label: "CALL Entry",
              data: [],
              borderColor: "#10b981",
              backgroundColor: "#10b981",
              pointStyle: "triangle",
              pointRadius: 8,
              showLine: false
            },
            {
              label: "PUT Entry",
              data: [],
              borderColor: "#a78bfa",
              backgroundColor: "#a78bfa",
              pointStyle: "triangle",
              pointRotation: 180,
              pointRadius: 8,
              showLine: false
            }
          ]
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          plugins: { legend: { display: true, labels: { boxWidth: 10, font: { size: 11 } } } },
          scales: { x: { ticks: { maxTicksLimit: 8 } }, y: { beginAtZero: false } }
        }
      });

      const ctxPnl = document.getElementById("pnlChart").getContext("2d");
      const pnlGrad = ctxPnl.createLinearGradient(0, 0, 0, 230);
      pnlGrad.addColorStop(0, "rgba(16, 185, 129, 0.35)");
      pnlGrad.addColorStop(1, "rgba(16, 185, 129, 0.0)");

      pnlChart = new Chart(ctxPnl, {
        type: "line",
        data: {
          labels: ["Start"],
          datasets: [{
            label: "Cumulative P&L ($)",
            data: [0],
            borderColor: "#10b981",
            backgroundColor: pnlGrad,
            borderWidth: 2.5,
            pointRadius: 4,
            pointBackgroundColor: "#10b981",
            fill: true,
            tension: 0.3
          }]
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          plugins: { legend: { display: false } },
          scales: { x: { ticks: { maxTicksLimit: 6 } } }
        }
      });

      edgeBarChart = new Chart(document.getElementById("edgeBarChart").getContext("2d"), {
        type: "bar",
        data: {
          labels: ["CALLS", "PUTS", "09:45–11:30", "11:30–14:00", "14:00–15:30"],
          datasets: [{
            label: "Net P&L ($)",
            data: [0, 0, 0, 0, 0],
            backgroundColor: ["#38bdf8", "#a78bfa", "#10b981", "#f59e0b", "#ec4899"],
            borderRadius: 6
          }]
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          plugins: { legend: { display: false } }
        }
      });

      donutChart = new Chart(document.getElementById("donutChart").getContext("2d"), {
        type: "doughnut",
        data: {
          labels: ["Wins", "Losses"],
          datasets: [{
            data: [1, 0],
            backgroundColor: ["#10b981", "#f43f5e"],
            borderWidth: 0,
            hoverOffset: 4
          }]
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          cutout: "68%",
          plugins: { legend: { position: "bottom", labels: { boxWidth: 12 } } }
        }
      });
    }

    async function refreshDashboard() {
      const { k, s } = getSavedKeys();
      if (!k || !s) return;

      try {
        const todayIso = new Date(Date.now() - 8 * 3600 * 1000).toISOString();
        const [acct, positions, spyTrade, spyBars, fills] = await Promise.all([
          alpacaGet(`${TRADE_BASE}/account`, k, s),
          alpacaGet(`${TRADE_BASE}/positions`, k, s),
          alpacaGet(`${DATA_BASE}/stocks/SPY/trades/latest?feed=iex`, k, s),
          alpacaGet(`${DATA_BASE}/stocks/SPY/bars?timeframe=1Min&start=${encodeURIComponent(todayIso)}&limit=390&feed=iex`, k, s),
          alpacaGet(`${TRADE_BASE}/account/activities/FILL?page_size=100`, k, s)
        ]);

        // Account & Spot KPIs
        const eq = Number(acct.equity || 0);
        const lastEq = Number(acct.last_equity || eq);
        const acctPnl = eq - lastEq;
        document.getElementById("equity").textContent = "$" + eq.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
        document.getElementById("buyingPower").textContent = "Options BP: $" + Number(acct.options_buying_power || acct.buying_power || 0).toLocaleString(undefined, { maximumFractionDigits: 0 });

        const pnlEl = document.getElementById("dayPnl");
        pnlEl.textContent = fmtMoney(acctPnl);
        pnlEl.className = "kpi-val " + (acctPnl >= 0 ? "pos" : "neg");

        const spot = spyTrade?.trade?.p;
        if (spot) document.getElementById("spySpot").textContent = "$" + Number(spot).toFixed(2);

        // Build Round-Trips
        const allTrips = buildRoundTrips(fills);
        const todayTrips = allTrips.filter(t => t.isToday);
        const activeTrips = todayTrips.length ? todayTrips : allTrips.slice(-20);

        const todayLosses = todayTrips.filter(t => t.pnl < -0.01).length;
        const lossEl = document.getElementById("lossCount");
        lossEl.textContent = `${todayLosses} / 2`;
        lossEl.className = "kpi-val " + (todayLosses >= 2 ? "neg" : "");

        const wins = activeTrips.filter(t => t.pnl > 0.01);
        const losses = activeTrips.filter(t => t.pnl < -0.01);
        const wr = activeTrips.length ? Math.round((wins.length / activeTrips.length) * 100) : 0;
        const avgW = wins.length ? wins.reduce((a, b) => a + b.pnl, 0) / wins.length : 0;
        const avgL = losses.length ? losses.reduce((a, b) => a + b.pnl, 0) / losses.length : 0;

        document.getElementById("winRateVal").textContent = `${wr}% (${wins.length}W/${losses.length}L)`;
        document.getElementById("avgWinLoss").textContent = `Avg W: ${fmtMoney(avgW)} | Avg L: ${fmtMoney(avgL)}`;
        const realizedSum = todayTrips.reduce((a, b) => a + b.pnl, 0);
        document.getElementById("realizedSub").textContent = `Realized today: ${fmtMoney(realizedSum)}`;

        // Update Chart 1: 1m SPY + Call/Put Entry Pins
        const bars = spyBars?.bars || [];
        if (bars.length) {
          const labels = bars.map(b => new Date(b.t).toLocaleTimeString("en-US", { timeZone: "America/New_York", hour: "2-digit", minute: "2-digit", hour12: false }));
          const closes = bars.map(b => Number(b.c));
          document.getElementById("spyRange").textContent = `Low $${Math.min(...closes).toFixed(2)} • High $${Math.max(...closes).toFixed(2)}`;

          const callPins = new Array(labels.length).fill(null);
          const putPins = new Array(labels.length).fill(null);

          todayTrips.forEach(tr => {
            const hhmm = tr.entryTs.toLocaleTimeString("en-US", { timeZone: "America/New_York", hour: "2-digit", minute: "2-digit", hour12: false });
            const idx = labels.indexOf(hhmm);
            if (idx !== -1) {
              if (tr.optType === "CALL") callPins[idx] = closes[idx];
              else putPins[idx] = closes[idx];
            }
          });

          spyChart.data.labels = labels;
          spyChart.data.datasets[0].data = closes;
          spyChart.data.datasets[1].data = callPins;
          spyChart.data.datasets[2].data = putPins;
          spyChart.update("none");
        }

        // Update Chart 2: Cumulative P&L Curve
        let running = 0;
        const cumLabels = ["Start"];
        const cumData = [0];
        activeTrips.forEach((tr, i) => {
          running += tr.pnl;
          cumLabels.push(`#${i + 1} ${tr.exitTs.toLocaleTimeString("en-US", { timeZone: "America/New_York", hour: "2-digit", minute: "2-digit", hour12: false })}`);
          cumData.push(Number(running.toFixed(2)));
        });
        pnlChart.data.labels = cumLabels;
        pnlChart.data.datasets[0].data = cumData;
        pnlChart.data.datasets[0].borderColor = running >= 0 ? "#10b981" : "#f43f5e";
        pnlChart.update("none");

        // Update Chart 3: Edge Breakdown Bar Chart
        let callPnl = 0, putPnl = 0, amPnl = 0, midPnl = 0, pmPnl = 0;
        activeTrips.forEach(tr => {
          if (tr.optType === "CALL") callPnl += tr.pnl;
          else putPnl += tr.pnl;

          const etStr = tr.entryTs.toLocaleTimeString("en-US", { timeZone: "America/New_York", hour: "2-digit", minute: "2-digit", hour12: false });
          if (etStr < "11:30") amPnl += tr.pnl;
          else if (etStr < "14:00") midPnl += tr.pnl;
          else pmPnl += tr.pnl;
        });
        edgeBarChart.data.datasets[0].data = [callPnl, putPnl, amPnl, midPnl, pmPnl].map(v => Number(v.toFixed(2)));
        edgeBarChart.update("none");

        // Update Chart 4: Donut
        donutChart.data.datasets[0].data = activeTrips.length ? [wins.length, losses.length] : [1, 0];
        donutChart.update("none");

        // Positions Table
        const posBody = document.getElementById("positionsBody");
        if (!positions.length) {
          posBody.innerHTML = `<tr><td colspan="5" style="color: var(--muted);">Flat — scanning for post-flush hook</td></tr>`;
        } else {
          posBody.innerHTML = positions.map(p => {
            const upl = Number(p.unrealized_pl || 0);
            return `<tr>
              <td><strong>${p.symbol}</strong></td>
              <td>${p.qty}</td>
              <td>$${Number(p.avg_entry_price).toFixed(2)}</td>
              <td>$${Number(p.current_price).toFixed(2)}</td>
              <td class="${upl >= 0 ? "pos" : "neg"}"><strong>${fmtMoney(upl)}</strong></td>
            </tr>`;
          }).join("");
        }

        // Round-Trip Attribution Table
        const tripsBody = document.getElementById("tripsBody");
        if (!activeTrips.length) {
          tripsBody.innerHTML = `<tr><td colspan="8" style="color: var(--muted);">No completed round-trips yet</td></tr>`;
        } else {
          tripsBody.innerHTML = [...activeTrips].reverse().map(tr => {
            const inT = tr.entryTs.toLocaleTimeString("en-US", { timeZone: "America/New_York", hour12: false });
            const outT = tr.exitTs.toLocaleTimeString("en-US", { timeZone: "America/New_York", hour12: false });
            const sideTag = tr.optType === "CALL" ? "tag-call" : "tag-put";
            const resTag = tr.pnl >= 0 ? "tag-win" : "tag-loss";
            return `<tr>
              <td>${inT}</td>
              <td>${outT}</td>
              <td>${tr.holdSec}s</td>
              <td><span class="tag ${sideTag}">${tr.optType}</span></td>
              <td>${tr.symbol}</td>
              <td>$${tr.entryPx.toFixed(2)} → $${tr.exitPx.toFixed(2)}</td>
              <td class="${tr.retPct >= 0 ? "pos" : "neg"}">${tr.retPct >= 0 ? "+" : ""}${tr.retPct.toFixed(1)}%</td>
              <td><span class="tag ${resTag}">${fmtMoney(tr.pnl)}</span></td>
            </tr>`;
          }).join("");
        }

        document.getElementById("statusBadge").textContent = "LIVE • " + new Date().toLocaleTimeString("en-US", { timeZone: "America/New_York", hour12: false }) + " ET";
      } catch (e) {
        document.getElementById("statusBadge").textContent = "SYNC ERROR";
      }
    }

    initCharts();
    loadKeys();
    refreshDashboard();
    setInterval(refreshDashboard, 6000);
  </script>
</body>
</html>
