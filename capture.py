#!/usr/bin/env python3
"""
Daily flight-fare capture.

For the daily routes x HORIZONS, the CLOSE_IN searches and as many international
rotation routes as the month's free budget allows (see plan_searches), this queries
SerpAPI's Google Flights engine once per search and stores every flight returned, together
with Google's price insights for that trip (lowest fare, low/typical/high verdict,
typical range and ~60 days of daily price history). It then scrapes the national
aviation metrics and regenerates the dashboard and Excel downloads.

Usage:
    export SERPAPI_KEY=your_key_here      # or put the key in serpapi_key.txt
    python3 capture.py                    # fares + aviation + dashboard + Excel
    python3 capture.py --skip-fares       # aviation + dashboard + Excel only (no API calls)

A search already stored today is skipped, so a second press costs no credits, and
the monthly total never goes past the free plan's 250.
"""

import os
import sys
import math
import sqlite3
import calendar
import datetime as dt

import requests

import config
from render_dashboard import render
from export_excel import build_fares_excel, build_aviation_excel
import aviation_capture

SERPAPI_URL = "https://serpapi.com/search.json"


# --------------------------------------------------------------------------- #
# API key
# --------------------------------------------------------------------------- #
def get_api_key():
    key = os.environ.get("SERPAPI_KEY", "").strip()
    if key:
        return key
    for fname in ("serpapi_key.txt", ".serpapi_key"):
        if os.path.exists(fname):
            with open(fname) as fh:
                k = fh.read().strip()
                if k:
                    return k
    sys.exit(
        "No SerpAPI key found.\n"
        "  Set it with:  export SERPAPI_KEY=your_key\n"
        "  or save it in a file named 'serpapi_key.txt' next to this script."
    )


# --------------------------------------------------------------------------- #
# Database
# --------------------------------------------------------------------------- #
def init_db(conn):
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS prices (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            captured_at  TEXT NOT NULL,   -- ISO timestamp of this run
            capture_date TEXT NOT NULL,   -- YYYY-MM-DD of this run
            sector       TEXT NOT NULL,
            origin       TEXT NOT NULL,
            destination  TEXT NOT NULL,
            target_date  TEXT NOT NULL,   -- the flight's departure date
            horizon      TEXT NOT NULL,   -- +2wk / +3d
            airline      TEXT,
            flight_number TEXT,
            dep_time     TEXT,            -- HH:MM
            arr_time     TEXT,            -- HH:MM
            duration_min INTEGER,
            stops        INTEGER,
            price        REAL,
            currency     TEXT,
            tracked      INTEGER DEFAULT 0,
            target_label TEXT,
            source       TEXT DEFAULT 'SerpAPI/Google Flights'
        )
        """
    )
    # Per-flight detail from the same search (added Dec 2026; older rows are NULL).
    have = {r[1] for r in conn.execute("PRAGMA table_info(prices)")}
    for col, typ in (("airplane", "TEXT"), ("legroom", "TEXT"),
                     ("often_delayed", "INTEGER"), ("co2_kg", "REAL")):
        if col not in have:
            conn.execute(f"ALTER TABLE prices ADD COLUMN {col} {typ}")
    # Avoid duplicate rows if the script is run twice in one day.
    conn.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uniq_row
        ON prices (capture_date, sector, target_date, airline, flight_number, dep_time)
        """
    )
    # Google's verdict on each searched trip, and its daily price history.
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS price_insights (
            capture_date TEXT NOT NULL,
            sector       TEXT NOT NULL,
            target_date  TEXT NOT NULL,
            horizon      TEXT NOT NULL,
            lowest_price REAL,
            price_level  TEXT,            -- low / typical / high
            typical_low  REAL,
            typical_high REAL,
            PRIMARY KEY (capture_date, sector, target_date, horizon)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS price_history (
            sector       TEXT NOT NULL,
            target_date  TEXT NOT NULL,   -- the travel date the history is for
            obs_date     TEXT NOT NULL,   -- the day Google saw this lowest fare
            price        REAL,
            capture_date TEXT NOT NULL,
            horizon      TEXT NOT NULL,
            PRIMARY KEY (sector, target_date, obs_date)
        )
        """
    )
    conn.commit()


# --------------------------------------------------------------------------- #
# Parsing helpers
# --------------------------------------------------------------------------- #
def _hhmm(timestr):
    """Google Flights time looks like '2024-05-01 09:00' -> return '09:00'."""
    if not timestr:
        return None
    parts = timestr.split(" ")
    return parts[1] if len(parts) == 2 else timestr


def parse_flights(payload, sector, max_stops=0):
    """Yield dicts for every itinerary with <= max_stops in a SerpAPI response.

    For a multi-leg (one-stop) itinerary the identity is taken from the first
    leg (marketing carrier + flight number + departure time), the arrival from
    the last leg, and the price/duration from the whole itinerary.
    """
    itineraries = (payload.get("best_flights") or []) + (payload.get("other_flights") or [])
    for it in itineraries:
        legs = it.get("flights") or []
        if not legs:
            continue
        stops = len(legs) - 1
        if stops > max_stops:
            continue
        first, last = legs[0], legs[-1]
        co2_g = (it.get("carbon_emissions") or {}).get("this_flight")
        yield {
            "airline": first.get("airline"),
            "flight_number": first.get("flight_number"),
            "dep_time": _hhmm((first.get("departure_airport") or {}).get("time")),
            "arr_time": _hhmm((last.get("arrival_airport") or {}).get("time")),
            "duration_min": it.get("total_duration"),
            "stops": stops,
            "price": it.get("price"),
            "airplane": first.get("airplane"),
            "legroom": first.get("legroom"),
            "often_delayed": 1 if any(l.get("often_delayed_by_over_30_min") for l in legs) else 0,
            "co2_kg": round(co2_g / 1000, 1) if co2_g else None,
        }


def store_insights(conn, payload, capture_date, sector, target_date, horizon):
    """Save Google's price insights for this trip. Returns history points stored."""
    pi = payload.get("price_insights") or {}
    if not pi:
        return 0
    tr = pi.get("typical_price_range") or []
    conn.execute(
        "INSERT OR REPLACE INTO price_insights VALUES (?,?,?,?,?,?,?,?)",
        (capture_date, sector, target_date, horizon, pi.get("lowest_price"), pi.get("price_level"),
         tr[0] if len(tr) > 0 else None, tr[1] if len(tr) > 1 else None),
    )
    n = 0
    for point in pi.get("price_history") or []:
        if len(point) < 2:
            continue
        obs = dt.datetime.fromtimestamp(point[0], dt.timezone.utc).date().isoformat()
        conn.execute(
            """INSERT OR REPLACE INTO price_history
               (sector, target_date, obs_date, price, capture_date, horizon) VALUES (?,?,?,?,?,?)""",
            (sector, target_date, obs, point[1], capture_date, horizon),
        )
        n += 1
    return n


# --------------------------------------------------------------------------- #
# Capture
# --------------------------------------------------------------------------- #
def fetch(api_key, origin, destination, outbound_date):
    params = {
        "engine": "google_flights",
        "departure_id": origin,
        "arrival_id": destination,
        "outbound_date": outbound_date,
        "type": "2",  # one-way
        "currency": config.CURRENCY,
        "gl": config.COUNTRY,
        "hl": config.LANGUAGE,
        "api_key": api_key,
    }
    resp = requests.get(SERPAPI_URL, params=params, timeout=60)
    resp.raise_for_status()
    data = resp.json()
    if data.get("error"):
        raise RuntimeError(f"SerpAPI error: {data['error']}")
    return data


def searches_left(api_key, conn, today):
    """(searches left this month, where the number came from). SerpAPI's account
    endpoint is free; if it fails, count the searches stored this month instead."""
    try:
        r = requests.get("https://serpapi.com/account.json", params={"api_key": api_key}, timeout=20)
        left = r.json().get("plan_searches_left")
        if left is not None:
            return int(left), "SerpAPI account"
    except Exception:
        pass
    used = conn.execute(
        "SELECT COUNT(*) FROM (SELECT DISTINCT capture_date, sector, horizon FROM prices WHERE capture_date LIKE ?)",
        (today.strftime("%Y-%m") + "%",)).fetchone()[0]
    return config.MONTHLY_SEARCH_BUDGET - used, "searches stored this month"


def plan_searches(conn, today, left):
    """[(sector_dict, horizon_label, travel_date)] for this press, within budget.

    Priority: fixed searches (daily routes x horizons, then close-in), then peak travel
    dates that are due (about weekly from 60 days out), then rotation routes from the
    surplus - what is left after reserving the fixed searches for every press still
    expected this month (from this month's pressing rate). Rotation picks the routes
    captured longest ago. A second press on the same day only fills in what failed."""
    daily = [s for s in config.SECTORS if s.get("every", "daily") == "daily"]
    pool = [s for s in config.SECTORS if s.get("every") == "rotate"]
    by_sector = {s["sector"]: s for s in config.SECTORS}
    ahead = lambda days: (today + dt.timedelta(days=days)).isoformat()   # noqa: E731
    fixed = [(s, label, ahead(days)) for s in daily for label, days in config.HORIZONS]
    fixed += [(by_sector[sec], label, ahead(days)) for sec, label, days in getattr(config, "CLOSE_IN", [])
              if sec in by_sector]

    day0 = today.isoformat()
    done = {(r[0], r[1]) for r in conn.execute(
        "SELECT DISTINCT sector, horizon FROM prices WHERE capture_date=?", (day0,))}
    todo = [f for f in fixed if (f[0]["sector"], f[1]) not in done]

    peaks = []
    for name, date, routes in getattr(config, "PEAKS", []):
        to_go = (dt.date.fromisoformat(date) - today).days
        if not 0 < to_go <= getattr(config, "PEAK_WINDOW_DAYS", 60):
            continue
        for sec in routes:
            label = f"peak:{name}"
            last = conn.execute("SELECT MAX(capture_date) FROM prices WHERE sector=? AND horizon=?",
                                (sec, label)).fetchone()[0]
            if sec in by_sector and (not last or (today - dt.date.fromisoformat(last)).days
                                     >= getattr(config, "PEAK_EVERY_DAYS", 7)):
                peaks.append((by_sector[sec], label, date))

    days_in_month = calendar.monthrange(today.year, today.month)[1]
    pressed = conn.execute(
        "SELECT COUNT(DISTINCT capture_date) FROM prices WHERE capture_date LIKE ? AND capture_date < ?",
        (today.strftime("%Y-%m") + "%", day0)).fetchone()[0]
    rate = pressed / (today.day - 1) if today.day > 1 else 0.9
    rate = min(1.0, max(0.5, rate))
    presses_left = max(1, round((days_in_month - today.day + 1) * rate))
    spend = max(0, left - config.BUDGET_RESERVE)
    todo = todo[:spend]                                   # never past the budget
    peaks = peaks[:max(0, spend - len(todo))]
    surplus = spend - len(fixed) * presses_left - len(peaks)   # beyond what fixed needs all month
    n_rot = 0
    if not done and surplus > 0:
        n_rot = min(len(pool), math.ceil(surplus / presses_left), spend - len(todo) - len(peaks))
    main, main_days = config.HORIZONS[0]
    last = dict(conn.execute("SELECT sector, MAX(capture_date) FROM prices WHERE horizon=? GROUP BY sector", (main,)))
    pool.sort(key=lambda s: last.get(s["sector"]) or "")
    rot = [(s, main, ahead(main_days)) for s in pool[:max(0, n_rot)]]
    info = (f"budget: {left} left, keep {config.BUDGET_RESERVE} spare; ~{presses_left} presses left this month "
            f"(pressing {rate:.0%} of days) -> {len(todo)} fixed + {len(peaks)} peak + {len(rot)} rotation search(es)")
    return todo + peaks + rot, info


def already_captured(conn, capture_date, sector, horizon):
    return conn.execute(
        "SELECT 1 FROM prices WHERE capture_date=? AND sector=? AND horizon=? LIMIT 1",
        (capture_date, sector, horizon),
    ).fetchone() is not None


def capture_fares():
    api_key = get_api_key()
    now = dt.datetime.now()
    capture_date = now.date().isoformat()
    captured_at = now.isoformat(timespec="seconds")

    conn = sqlite3.connect(config.DB_PATH)
    init_db(conn)

    left, source = searches_left(api_key, conn, now.date())
    plan, info = plan_searches(conn, now.date(), left)
    print(f"[budget] {info} ({source})")
    calls = rows_inserted = skipped = 0
    for sec, label, target_date in plan:
        print(f"[{sec['sector']}] {label}  dep {target_date} ...", end=" ", flush=True)
        if already_captured(conn, capture_date, sec["sector"], label):
            print("already captured today, skipped (no credit used)")
            skipped += 1
            continue
        try:
            payload = fetch(api_key, sec["origin"], sec["destination"], target_date)
            calls += 1
        except Exception as e:
            print(f"FAILED ({e})")
            continue

        n = 0
        for f in parse_flights(payload, sec["sector"], sec.get("max_stops", 0)):
            try:
                before = conn.total_changes
                conn.execute(
                    """
                    INSERT OR IGNORE INTO prices
                    (captured_at, capture_date, sector, origin, destination,
                     target_date, horizon, airline, flight_number, dep_time,
                     arr_time, duration_min, stops, price, currency,
                     airplane, legroom, often_delayed, co2_kg)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        captured_at, capture_date, sec["sector"],
                        sec["origin"], sec["destination"], target_date, label,
                        f["airline"], f["flight_number"], f["dep_time"],
                        f["arr_time"], f["duration_min"], f["stops"], f["price"],
                        config.CURRENCY, f["airplane"], f["legroom"],
                        f["often_delayed"], f["co2_kg"],
                    ),
                )
                rows_inserted += conn.total_changes - before
                n += 1
            except sqlite3.Error as e:
                print(f"(db error: {e})", end=" ")
        hist = store_insights(conn, payload, capture_date, sec["sector"], target_date, label)
        conn.commit()
        print(f"{n} flights, {hist} price-history points")

    conn.close()
    print(f"\nDone. {calls} API calls, {skipped} skipped, {rows_inserted} new fare rows stored.")


def main(argv):
    if "--skip-fares" not in argv:
        capture_fares()
    # National aviation metrics (separate free source; never blocks fares).
    aviation_capture.capture()

    render()  # rebuild dashboard.html
    build_fares_excel()  # refresh downloadable Excel
    build_aviation_excel()
    print(f"Dashboard updated: {os.path.abspath(config.DASHBOARD_PATH)}")


if __name__ == "__main__":
    main(sys.argv[1:])
