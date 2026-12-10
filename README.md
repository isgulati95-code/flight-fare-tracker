# Flight Fare Tracker

Tracks daily fares on 8 routes with **SerpAPI's Google Flights** engine, plus national
aviation metrics from the **Ministry of Civil Aviation**, and publishes a dashboard and
two Excel downloads: https://isgulati95-code.github.io/flight-fare-tracker/

## What it captures

### A. Fares (SerpAPI / Google Flights) — on your button press
- **Daily routes (every press):** Delhi→Mumbai, Bengaluru→Mumbai, Delhi→Hyderabad, Delhi→Goa,
  Mumbai→Chennai, Delhi→Dubai (nonstop).
- **Rotation routes (international, IndiGo-heavy):** Mumbai→Singapore, Delhi→London (up to 1 stop),
  Mumbai→Dubai, Mumbai→Abu Dhabi, Delhi→Bangkok, Hyderabad→Dubai, Mumbai→Jeddah. Each press
  searches the ones captured longest ago, as many as the month's spare budget allows.
- **Horizon:** travel 14 days ahead, every flight returned. Plus **Delhi→Mumbai 3 days ahead**
  (`CLOSE_IN` in `config.py`) so the same travel date is priced both 14 and 3 days out.
- **Peak travel dates** (`PEAKS` in `config.py`: Christmas, New Year, Holi, summer, Diwali) are
  priced about once a week from 60 days out, ahead of the rotation routes, inside the budget.
- **Per flight:** price, times, stops, aircraft, legroom, "often delayed 30+ min", CO₂.
- **Per search, Google's price insights:** cheapest fare, low/typical/high verdict, typical
  range, and ~60 days of daily price history for that travel date (the booking curve).
- **Budget:** 7 fixed searches per press, plus rotation. Each press reads the searches left
  from SerpAPI (a free call) and spends only the surplus over what the fixed searches need for
  the rest of the month, keeping 5 spare — so the month never passes the free 250. Pressing
  every day ≈ each rotation route weekly; pressing 80% of days ≈ every 3–4 days.
  A search already stored today is skipped, so pressing twice costs nothing.

### B. National aviation (civilaviation.gov.in/dashboard) — automatic, several times a day
Domestic & international departures, passengers, movements and footfalls; per-airline
load factor and on-time performance. The source shows only the previous day, so the
scheduled job runs 5×/day (free — no SerpAPI) to avoid losing days. Values unchanged for
3+ days in a row (or a whole card unchanged) are flagged as stale and left out of averages.

## The dashboard
- **Data health** — days captured, searches used, latest aviation report, airline coverage.
- **What changed** — rolling 7-day signals (fare moves, Google's verdict, load factor…).
- **Fare index** — like-for-like weekly index: same flights week to week (geometric mean of
  their price changes), adjusted for travel weekday, routes weighted equally, chain-linked.
- **Period tables** — fare index, load factor, on-time, departures, passengers (MoM / QoQ).
- **Season check** — latest cheapest fare vs Google's typical range for this time of year.
- **Booking curve**, **Air India vs IndiGo** gap, **IndiGo load factor vs fares** (charts).
- **Routes** — up to 5 flights per airline per route, month average + latest, trend sparkline.

## Run
```bash
pip3 install -r requirements.txt
python3 capture.py               # fares + aviation + dashboard + Excel (needs the SerpAPI key)
python3 capture.py --skip-fares  # aviation + dashboard + Excel only (no searches)
```
Key: `SERPAPI_KEY` env var or `serpapi_key.txt` (gitignored — never commit it).

## Files
| File | Purpose |
|---|---|
| `config.py` | Routes, horizon, close-in searches, display settings |
| `capture.py` | A run: fare searches (+ insights) → aviation → dashboard → Excel |
| `aviation_capture.py` | Scrapes the MoCA daily dashboard into `aviation.db` |
| `analytics.py` | Fare index, booking curve, airline gap, Google check, health, signals |
| `charts.py` | Inline-SVG charts (no JavaScript) |
| `render_dashboard.py` | Builds `dashboard.html` (published as `index.html`) |
| `export_excel.py` | Builds `fares.xlsx` and `aviation.xlsx` |
| `prices.db` / `aviation.db` | SQLite history (tables `prices`, `price_insights`, `price_history`; `aviation`) |
| `.github/workflows/capture.yml` | The fare button (Actions → Daily fare capture → Run workflow) |
| `.github/workflows/aviation.yml` | Scheduled aviation-only job |
