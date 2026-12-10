#!/usr/bin/env python3
"""
Analysis behind the dashboard and Excel. Everything here reads prices.db /
aviation.db and returns plain Python structures; render_dashboard.py and
export_excel.py only lay them out.

  * Fare index      - like-for-like: the same flights week to week (geometric
                      mean of their price changes), prices adjusted for travel
                      weekday, routes weighted equally, chain-linked (first week = 100).
  * Booking curve   - Google's daily lowest fare for each searched travel date,
                      indexed to 14 days before departure = 100.
  * Close-in premium- the same flight priced 14 days out and a few days out.
  * Airline gap     - Air India's weekday-adjusted median fare vs IndiGo's.
  * Google check    - the latest lowest fare vs Google's typical range.
  * Aviation        - MoCA daily values with stale repeats flagged.
  * Health/signals  - coverage, airline drop-outs, and the "what changed" list.
"""

import os
import math
import sqlite3
import statistics
import datetime as dt
from collections import defaultdict

import config

AVIATION_DB = "aviation.db"
SECTOR_INFO = {s["sector"]: s for s in config.SECTORS}
SCOPE_OF = {s["sector"]: s["scope"] for s in config.SECTORS}
NAME_OF = {s["sector"]: s["name"] for s in config.SECTORS}
ALL = [s["sector"] for s in config.SECTORS]
DOM = [s for s in ALL if SCOPE_OF[s] == "domestic"]
INTL = [s for s in ALL if SCOPE_OF[s] == "international"]
SCOPES = [("All routes", ALL), ("Domestic", DOM), ("International", INTL)]
AIRLINES = list(config.FEATURED_AIRLINES) + [None]          # None = all airlines
MAIN = getattr(config, "MAIN_HORIZON", "+2wk")
CLOSE_IN = getattr(config, "CLOSE_IN", [])
STALE_RUN = 3          # a value unchanged this many report days in a row is a stale repeat


def d(s):
    return dt.date.fromisoformat(s)


def week_of(day):
    """Monday of the week containing `day`."""
    return day - dt.timedelta(days=day.weekday())


def week_month(week):
    """Month a week belongs to (by its Thursday, as in ISO weeks)."""
    return (week + dt.timedelta(days=3)).strftime("%Y-%m")


def pct(a, b):
    return (a / b - 1) * 100 if (a is not None and b) else None


def fkey(r):
    return (r["sector"], r["airline"], r["flight_number"] or r["dep_time"] or "?")


def _connect(path):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


# --------------------------------------------------------------------------- #
# fares
# --------------------------------------------------------------------------- #
def fare_rows(horizon=None):
    """Priced rows (dicts) for one horizon (default: the main one)."""
    if not os.path.exists(config.DB_PATH):
        return []
    conn = _connect(config.DB_PATH)
    try:
        rows = conn.execute(
            "SELECT captured_at, capture_date, sector, target_date, airline, flight_number, dep_time, price "
            "FROM prices WHERE horizon=? AND price IS NOT NULL", (horizon or MAIN,)).fetchall()
    except sqlite3.OperationalError:
        rows = []
    conn.close()
    return [dict(r) for r in rows if r["sector"] in SCOPE_OF]


def weekday_factors(rows):
    """{scope: {weekday: factor}} - median of price / the flight's own median by
    TRAVEL weekday, normalised so the seven factors average 1."""
    by_flight = defaultdict(list)
    for r in rows:
        by_flight[fkey(r)].append(r["price"])
    fmed = {k: statistics.median(v) for k, v in by_flight.items()}
    acc = defaultdict(lambda: defaultdict(list))
    for r in rows:
        acc[SCOPE_OF[r["sector"]]][d(r["target_date"]).weekday()].append(r["price"] / fmed[fkey(r)])
    out = {}
    for scope, byw in acc.items():
        f = {w: statistics.median(v) for w, v in byw.items() if len(v) >= 20}
        mean = sum(f.values()) / len(f) if f else 1.0
        out[scope] = {w: f.get(w, mean) / mean for w in range(7)}
    return out


def weekly_flight_prices(rows, factors):
    """{week: {flight key: mean weekday-adjusted price}}"""
    acc = defaultdict(lambda: defaultdict(list))
    for r in rows:
        f = factors.get(SCOPE_OF[r["sector"]], {}).get(d(r["target_date"]).weekday(), 1.0)
        acc[week_of(d(r["capture_date"]))][fkey(r)].append(r["price"] / f)
    return {w: {k: sum(v) / len(v) for k, v in fl.items()} for w, fl in acc.items()}


LOG_CAP = math.log(3)   # a single flight's weekly move is capped at x3 / /3 (bad-data guard)


def _link(cur, prev, sectors, airline=None):
    """Log price change between two {flight: price} snapshots for a cohort: per route,
    the average log change of flights present in both (a geometric mean, so a spike
    that reverses cancels out exactly); routes weighted equally. None if nothing matches."""
    logs = []
    for s in sectors:
        m = [max(-LOG_CAP, min(LOG_CAP, math.log(p / prev[k]))) for k, p in cur.items()
             if k[0] == s and (airline is None or k[1] == airline) and prev.get(k)]
        if m:
            logs.append(sum(m) / len(m))
    return sum(logs) / len(logs) if logs else None


def chain_index(weekly, sectors, airline=None):
    """Chain-linked weekly index (first week with data = 100).

    Each week links to the last week that had a value, through the flights present
    in both. A week with no matched flights stays a gap rather than a guess."""
    idx, prev, level = {}, None, 100.0
    for w in sorted(weekly):
        cur = {k: p for k, p in weekly[w].items()
               if k[0] in sectors and (airline is None or k[1] == airline)}
        if not cur:
            continue
        if prev is not None:
            step = _link(cur, prev, sectors, airline)
            if step is None:
                continue
            level *= math.exp(step)
        idx[w], prev = level, cur
    return idx


def window_prices(fm, start, end):
    """{flight: mean weekday-adjusted price} over capture days start..end."""
    acc = defaultdict(list)
    for r in fm["rows"]:
        if start <= d(r["capture_date"]) <= end:
            f = fm["factors"].get(SCOPE_OF[r["sector"]], {}).get(d(r["target_date"]).weekday(), 1.0)
            acc[fkey(r)].append(r["price"] / f)
    return {k: sum(v) / len(v) for k, v in acc.items()}


def window_change(fm, sectors, airline=None, lag=7):
    """% change, like-for-like, of the 7 days to the latest capture vs the 7 days
    ending `lag` days earlier."""
    end = max(d(r["capture_date"]) for r in fm["rows"])
    cur = window_prices(fm, end - dt.timedelta(days=6), end)
    prev = window_prices(fm, end - dt.timedelta(days=6 + lag), end - dt.timedelta(days=lag))
    step = _link(cur, prev, sectors, airline)
    return (math.exp(step) - 1) * 100 if step is not None else None


def window_gap(fm, start, end, a="Air India", b="IndiGo"):
    """Mean over domestic routes of a's median fare vs b's, capture days start..end."""
    snap = window_prices(fm, start, end)
    vals = []
    for s in DOM:
        pa = [p for k, p in snap.items() if k[0] == s and k[1] == a]
        pb = [p for k, p in snap.items() if k[0] == s and k[1] == b]
        if pa and pb:
            vals.append(pct(statistics.median(pa), statistics.median(pb)))
    return sum(vals) / len(vals) if len(vals) >= 2 else None


def period_mean(idx, months):
    vals = [v for w, v in idx.items() if week_month(w) in months]
    return sum(vals) / len(vals) if vals else None


def airline_gaps(weekly, a="Air India", b="IndiGo"):
    """({sector: {week: % a above b}}, {week: mean over domestic routes})."""
    by_route = defaultdict(dict)
    for w, fl in weekly.items():
        for s in ALL:
            pa = [p for k, p in fl.items() if k[0] == s and k[1] == a]
            pb = [p for k, p in fl.items() if k[0] == s and k[1] == b]
            if pa and pb:
                by_route[s][w] = pct(statistics.median(pa), statistics.median(pb))
    dom = {}
    for w in sorted(weekly):
        vals = [by_route[s][w] for s in DOM if w in by_route.get(s, {})]
        if len(vals) >= 2:
            dom[w] = sum(vals) / len(vals)
    return dict(by_route), dom


def fare_model():
    """Everything fare-side the dashboard needs, computed once."""
    rows = fare_rows()
    if not rows:
        return None
    factors = weekday_factors(rows)
    weekly = weekly_flight_prices(rows, factors)
    ix = {(label, a): chain_index(weekly, secs, a) for label, secs in SCOPES for a in AIRLINES}
    route_ix = {(s, a): chain_index(weekly, [s], a) for s in ALL for a in AIRLINES}
    gap_route, gap_dom = airline_gaps(weekly)
    return {"rows": rows, "factors": factors, "weekly": weekly, "ix": ix, "route_ix": route_ix,
            "gap_route": gap_route, "gap_dom": gap_dom}


# --------------------------------------------------------------------------- #
# Google price insights: booking curve, close-in premium, typical-range check
# --------------------------------------------------------------------------- #
def _table(sql, args=()):
    if not os.path.exists(config.DB_PATH):
        return []
    conn = _connect(config.DB_PATH)
    try:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()


def booking_curves():
    """{group: {"points": [(days_before, index)], "n": travel dates}} with the lowest
    fare indexed to 14 days before departure = 100 (median across travel dates)."""
    curves = defaultdict(dict)
    for r in _table("SELECT sector, target_date, obs_date, price FROM price_history WHERE price IS NOT NULL"):
        lead = (d(r["target_date"]) - d(r["obs_date"])).days
        if 0 < lead <= 90:
            curves[(r["sector"], r["target_date"])][lead] = r["price"]
    for r in _table("SELECT capture_date, sector, target_date, lowest_price FROM price_insights "
                    "WHERE lowest_price IS NOT NULL"):
        lead = (d(r["target_date"]) - d(r["capture_date"])).days
        if 0 < lead <= 90:
            curves[(r["sector"], r["target_date"])][lead] = r["lowest_price"]
    groups = [("Domestic", DOM), ("International", INTL)]
    groups += [(NAME_OF[s], [s]) for s, _l, _d in CLOSE_IN if s in NAME_OF]
    out = {}
    for name, secs in groups:
        acc, n = defaultdict(list), 0
        for (s, _t), c in curves.items():
            if s not in secs:
                continue
            ref = next((c[l] for l in (14, 15, 13, 16) if c.get(l)), None)
            if not ref:
                continue
            n += 1
            for lead, p in c.items():
                acc[lead].append(100 * p / ref)
        if n:
            out[name] = {"points": sorted(((l, statistics.median(v)) for l, v in acc.items()), reverse=True),
                         "n": n}
    return out


def close_in_premium():
    """{sector: {"label", "days", "by_date": [(travel date, median %, n)], "median"}} -
    the same flights priced at the main horizon and at the close-in horizon."""
    out = {}
    for sector, label, days in CLOSE_IN:
        far = {(r["target_date"], fkey(r)): r["price"] for r in fare_rows(MAIN) if r["sector"] == sector}
        near = {(r["target_date"], fkey(r)): r["price"] for r in fare_rows(label) if r["sector"] == sector}
        by_date = defaultdict(list)
        for k, p in near.items():
            if k in far and far[k]:
                by_date[k[0]].append(pct(p, far[k]))
        rows = [(t, statistics.median(v), len(v)) for t, v in sorted(by_date.items())]
        out[sector] = {"label": label, "days": days, "by_date": rows,
                       "median": statistics.median([m for _t, m, _n in rows]) if rows else None}
    return out


def google_checks():
    """{sector: latest Google verdict + % vs the middle of its typical range + recent mix}."""
    rows = _table("SELECT * FROM price_insights WHERE horizon=? ORDER BY capture_date", (MAIN,))
    by = defaultdict(list)
    for r in rows:
        by[r["sector"]].append(r)
    out = {}
    for s, rs in by.items():
        last = rs[-1]
        mid = ((last["typical_low"] or 0) + (last["typical_high"] or 0)) / 2 or None
        recent = rs[-30:]
        out[s] = {"date": last["capture_date"], "lowest": last["lowest_price"], "level": last["price_level"],
                  "low": last["typical_low"], "high": last["typical_high"],
                  "vs_mid": pct(last["lowest_price"], mid),
                  "share_high": sum(r["price_level"] == "high" for r in recent) / len(recent),
                  "n": len(rs)}
    return out


# --------------------------------------------------------------------------- #
# aviation (MoCA daily dashboard)
# --------------------------------------------------------------------------- #
def _report_dt(rd):
    try:
        return dt.datetime.strptime(rd.strip(), "%d %B %Y")
    except (ValueError, AttributeError):
        return None


def aviation_rows(include_repeats=False):
    """[{rd, dt, rmonth, section, item, val, repeat}]. A value is a stale repeat when it
    is unchanged for STALE_RUN report days in a row, or when the whole card (every
    item in the section) is unchanged from the previous report day."""
    if not os.path.exists(AVIATION_DB):
        return []
    conn = _connect(AVIATION_DB)
    try:
        raw = conn.execute("SELECT report_date, section, item, value_num FROM aviation "
                           "WHERE value_num IS NOT NULL").fetchall()
    except sqlite3.OperationalError:
        raw = []
    conn.close()
    rows = []
    for r in raw:
        t = _report_dt(r["report_date"])
        if t:
            rows.append({"rd": r["report_date"], "dt": t, "rmonth": t.strftime("%Y-%m"),
                         "section": r["section"], "item": r["item"], "val": r["value_num"], "repeat": False})
    card = defaultdict(dict)
    for r in rows:
        card[(r["section"], r["dt"])][r["item"]] = r["val"]
    dates = defaultdict(list)
    for sec, t in card:
        dates[sec].append(t)
    prev_of = {}
    for sec, ds in dates.items():
        ds.sort()
        for a, b in zip(ds, ds[1:]):
            prev_of[(sec, b)] = a
    series = defaultdict(list)
    for r in rows:
        series[(r["section"], r["item"])].append(r)
    for (sec, _item), rs in series.items():
        rs.sort(key=lambda r: r["dt"])
        run = 1
        for i, r in enumerate(rs):
            run = run + 1 if i and rs[i - 1]["val"] == r["val"] else 1
            p = prev_of.get((sec, r["dt"]))
            whole = p is not None and len(card[(sec, r["dt"])]) >= 2 and card[(sec, r["dt"])] == card[(sec, p)]
            r["repeat"] = run >= STALE_RUN or whole
    return rows if include_repeats else [r for r in rows if not r["repeat"]]


def av_avg(rows, section, item, months):
    vals = [r["val"] for r in rows if r["section"] == section and r["item"] == item and r["rmonth"] in months]
    return sum(vals) / len(vals) if vals else None


def av_latest(rows, section, item):
    cand = [r for r in rows if r["section"] == section and r["item"] == item]
    return max(cand, key=lambda r: r["dt"]) if cand else None


def av_weekly(rows, section, item):
    acc = defaultdict(list)
    for r in rows:
        if r["section"] == section and r["item"] == item:
            acc[week_of(r["dt"].date())].append(r["val"])
    return {w: sum(v) / len(v) for w, v in acc.items()}


# --------------------------------------------------------------------------- #
# data health
# --------------------------------------------------------------------------- #
def coverage_gaps(rows):
    """Past periods when a featured airline mostly vanished from the results:
    [(airline, first day, last day, capture days)] - daily flight count below half
    its usual level across all routes."""
    per_day = defaultdict(lambda: defaultdict(int))
    for r in rows:
        per_day[r["capture_date"]][r["airline"]] += 1
    days = sorted(per_day)
    out = []
    for a in config.FEATURED_AIRLINES:
        counts = [per_day[x][a] for x in days]
        if not counts:
            continue
        usual = statistics.median(counts)
        start = prev = None
        n = 0
        for x, c in zip(days, counts):
            low = usual >= 4 and c < usual / 2
            if low and start is None:
                start, n = x, 0
            if low:
                prev, n = x, n + 1
            if not low and start is not None:
                out.append((a, start, prev, n))
                start = None
        if start is not None:
            out.append((a, start, prev, n))
    return [g for g in out if g[3] >= 2]


def coverage_alerts(rows):
    """Featured airlines missing today vs their usual count on each route."""
    days = sorted({r["capture_date"] for r in rows})
    if len(days) < 5:
        return []
    today, history = days[-1], days[-29:-1]
    cnt = defaultdict(int)
    for r in rows:
        cnt[(r["capture_date"], r["sector"], r["airline"])] += 1
    alerts = []
    for a in config.FEATURED_AIRLINES:
        missing = []
        for s in ALL:
            usual = statistics.median([cnt[(x, s, a)] for x in history])
            if usual >= 2 and cnt[(today, s, a)] < usual / 2:
                missing.append((s, cnt[(today, s, a)], usual))
        if missing:
            alerts.append((a, missing))
    return alerts


def health(fm, av_all):
    today = dt.date.today()
    win = {today - dt.timedelta(days=i) for i in range(30)}
    fare_days = sorted({r["capture_date"] for r in (fm or {}).get("rows", [])})
    av_ok = sorted({r["dt"].date() for r in av_all if not r["repeat"]})
    searches = _table("SELECT DISTINCT capture_date, sector, horizon FROM prices WHERE capture_date LIKE ?",
                      (today.strftime("%Y-%m") + "%",))
    last_run = _table("SELECT MAX(captured_at) AS t FROM prices")
    return {
        "fare_days_30": sum(d(x) in win for x in fare_days),
        "av_days_30": sum((x + dt.timedelta(days=1)) in win for x in av_ok),
        "last_fare_run": (last_run[0]["t"] if last_run else None),
        "last_av": av_ok[-1] if av_ok else None,
        "repeats": sum(r["repeat"] for r in av_all),
        "searches_month": len(searches),
        "alerts": coverage_alerts(fm["rows"]) if fm else [],
        "gaps": coverage_gaps(fm["rows"]) if fm else [],
    }


# --------------------------------------------------------------------------- #
# "what changed" signals
# --------------------------------------------------------------------------- #
def signals(fm, google, curves, premium, av_rows, hl):
    """[(css tone, html-safe text)] - the short list at the top of the dashboard."""
    out = []
    for a, missing in hl.get("alerts", []):
        names = ", ".join(f"{NAME_OF[s]} ({n} vs ~{u:.0f})" for s, n, u in missing[:4])
        out.append(("alert", f"{a} is missing from today's results on {len(missing)} route(s): {names}. "
                             "Its fares for today are incomplete."))
    if fm:
        for label, secs in (("Domestic", DOM), ("International", INTL)):
            ch, ch4 = window_change(fm, secs), window_change(fm, secs, lag=28)
            if ch is not None:
                txt = f"{label} fares {ch:+.1f}% vs the previous 7 days (like-for-like)"
                if ch4 is not None:
                    txt += f", {ch4:+.1f}% vs 4 weeks earlier"
                out.append(("neg" if ch > 0.5 else "pos" if ch < -0.5 else "info", txt + "."))
        moves = sorted((m, s) for s in ALL for m in [window_change(fm, [s])] if m is not None)
        if len(moves) >= 2:
            (lo, slo), (hi, shi) = moves[0], moves[-1]
            out.append(("info", f"Biggest route moves (last 7 days): {NAME_OF[shi]} {hi:+.1f}%, "
                                f"{NAME_OF[slo]} {lo:+.1f}%."))
        end = max(d(r["capture_date"]) for r in fm["rows"])
        g_now = window_gap(fm, end - dt.timedelta(days=6), end)
        g_then = window_gap(fm, end - dt.timedelta(days=34), end - dt.timedelta(days=28))
        if g_now is not None:
            txt = f"Air India priced {g_now:+.1f}% vs IndiGo on domestic routes (last 7 days)"
            if g_then is not None:
                txt += f"; 4 weeks earlier {g_then:+.1f}%"
            out.append(("info", txt + "."))
    hi_routes = [s for s, g in google.items() if g["level"] == "high"]
    lo_routes = [s for s, g in google.items() if g["level"] == "low"]
    if hi_routes:
        out.append(("neg", "Google rates fares HIGH for its season on " +
                    ", ".join(f"{NAME_OF[s]} ({google[s]['vs_mid']:+.0f}% vs typical)" for s in hi_routes) + "."))
    if lo_routes:
        out.append(("pos", "Google rates fares LOW for its season on " +
                    ", ".join(NAME_OF[s] for s in lo_routes) + "."))
    for s, p in premium.items():
        if p["by_date"]:
            t, m, n = p["by_date"][-1]
            out.append(("info", f"{NAME_OF[s]}: booking {p['days']} days out cost {m:+.1f}% vs 14 days out "
                                f"for travel on {d(t):%d %b} ({n} matched flights)."))
    lf = av_latest(av_rows, "Passenger Load Factor", "IndiGo")
    if lf:
        m = av_avg(av_rows, "Passenger Load Factor", "IndiGo", {lf["rmonth"]})
        tone = "pos" if lf["val"] >= 90 else "info"
        out.append((tone, f"IndiGo load factor {lf['val']:.1f}% on {lf['dt']:%d %b} "
                          f"(month average {m:.1f}%)" + (" - running above 90%." if lf["val"] >= 90 else ".")))
    pax = av_latest(av_rows, "Domestic traffic", "Departing Pax")
    if pax:
        m = av_avg(av_rows, "Domestic traffic", "Departing Pax", {pax["rmonth"]})
        out.append(("info", f"Domestic departing passengers {pax['val']/1e5:.2f} lakh on {pax['dt']:%d %b} "
                            f"({pct(pax['val'], m):+.1f}% vs this month's average)."))
    return out
