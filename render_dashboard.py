#!/usr/bin/env python3
"""
Build a self-contained, JavaScript-free dashboard.html from prices.db / aviation.db.

Page, top to bottom:
  * Data health      - coverage of both sources, searches used, stale/missing data.
  * What changed     - short signals (fare moves, Google's verdict, load factor...).
  * Fare index       - like-for-like weekly index, IndiGo vs Air India (charts).
  * Period tables    - fare index, load factor, on-time, departures, passengers.
  * Season check     - latest cheapest fare vs Google's typical range per route.
  * Booking curve    - how the cheapest fare moves as departure approaches.
  * Air India vs IndiGo, and load factor next to fares (charts).
  * Routes           - up to MAX_PER_AIRLINE_DISPLAY flights per airline per route
                       (month average + latest), with a trend sparkline.
The analysis lives in analytics.py; charts in charts.py.
"""

import datetime as dt
import statistics
from collections import defaultdict
from html import escape

import config
import analytics as A
from charts import line_chart, sparkline

MAIN = A.MAIN


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def minutes(hhmm):
    if not hhmm or ":" not in hhmm:
        return None
    h, m = hhmm.split(":")[:2]
    try:
        return int(h) * 60 + int(m)
    except ValueError:
        return None


def month_of(date_str):
    return date_str[:7] if date_str else None


def month_label(ym):
    try:
        return dt.datetime.strptime(ym + "-01", "%Y-%m-%d").strftime("%b %Y")
    except (ValueError, TypeError):
        return ym or "—"


def ind(n):
    """Indian digit grouping: 389643 -> '3,89,643'."""
    import re
    n = int(round(n))
    s = str(abs(n))
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        head = re.sub(r"(\d)(?=(\d\d)+$)", r"\1,", head)
        s = head + "," + tail
    return ("-" if n < 0 else "") + s


def inr(n):
    return "₹" + ind(n)


def pct_html(pct, good_up=True, suffix="%"):
    """Coloured signed percentage. good_up=False -> up is red (fares/yield)."""
    if pct is None:
        return "<span class='flat'>—</span>"
    if abs(pct) < 0.05:
        return "<span class='flat'>±0" + suffix + "</span>"
    up = pct > 0
    cls = "pos" if (up == good_up) else "neg"
    arr = "▲" if up else "▼"
    return f"<span class='{cls}'>{arr}{abs(pct):.1f}{suffix}</span>"


def flight_stats(pts, month):
    """(avg, last, pct, n) over the given month's non-null prices."""
    mpts = [p for p in pts if p.get("price") is not None and month_of(p["date"]) == month]
    if not mpts:
        return (None, None, None, 0)
    prices = [p["price"] for p in mpts]
    avg = sum(prices) / len(prices)
    last = mpts[-1]["price"]
    pct = (last - avg) / avg * 100 if avg else None
    return (avg, last, pct, len(prices))


def month_ticks(dates):
    """x ticks at the first of each month in range (x = date ordinal)."""
    if not dates:
        return []
    lo, hi = min(dates), max(dates)
    out, m = [], dt.date(lo.year, lo.month, 1)
    while m <= hi:
        if m >= lo - dt.timedelta(days=3):
            out.append((m.toordinal(), m.strftime("%b")))
        m = dt.date(m.year + (m.month == 12), m.month % 12 + 1, 1)
    return out


def card(title, body, note="", cls=""):
    hn = f"<span class='hnote'>{note}</span>" if note else ""
    return f"<div class='card {cls}'><h3>{title} {hn}</h3>{body}</div>"


# --------------------------------------------------------------------------- #
# load fare data (every flight at the main horizon; full history)
# --------------------------------------------------------------------------- #
def load():
    """Return (flights, capture_dates, meta).

    flights[(sector, airline, fkey)] = {sector, airline, fno, dep, stops, pts:[{date,price}]}
    """
    import sqlite3
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT capture_date, sector, airline, dep_time, flight_number, price, stops FROM prices "
            "WHERE horizon=?", (MAIN,)).fetchall()
        meta = conn.execute(
            "SELECT COUNT(*) AS n, MIN(capture_date) AS first, MAX(capture_date) AS last FROM prices"
        ).fetchone()
    except sqlite3.OperationalError:
        conn.close()
        return {}, [], {"n": 0, "first": None, "last": None}
    conn.close()

    flights, capture_dates = {}, set()
    for r in rows:
        if r["sector"] not in A.SCOPE_OF:
            continue
        capture_dates.add(r["capture_date"])
        fkey = r["flight_number"] or r["dep_time"] or "?"
        key = (r["sector"], r["airline"], fkey)
        f = flights.setdefault(key, {"sector": r["sector"], "airline": r["airline"],
                                     "fno": r["flight_number"], "dep": r["dep_time"],
                                     "stops": r["stops"] or 0, "pts": []})
        f["pts"].append({"date": r["capture_date"], "price": r["price"]})
        if r["dep_time"]:
            f["dep"] = r["dep_time"]
        f["stops"] = r["stops"] or 0
    for f in flights.values():
        f["pts"].sort(key=lambda p: p["date"])
    return flights, sorted(capture_dates), meta


def _spread_pick(items, k):
    """Keep k items spread across the day (nearest to k anchors in 06:00–22:00)."""
    items = sorted(items, key=lambda f: (minutes(f["dep"]) if minutes(f["dep"]) is not None else 9999))
    if len(items) <= k:
        return items
    lo, hi = 6 * 60, 22 * 60
    anchors = [lo + i * (hi - lo) / (k - 1) for i in range(k)]
    chosen, used = [], set()
    for anc in anchors:
        best = None
        for idx, f in enumerate(items):
            if idx in used:
                continue
            fm = minutes(f["dep"]) if minutes(f["dep"]) is not None else 9999
            if best is None or abs(fm - anc) < abs((minutes(items[best]["dep"]) or 9999) - anc):
                best = idx
        if best is not None:
            used.add(best)
            chosen.append(items[best])
    return sorted(chosen, key=lambda f: (minutes(f["dep"]) if minutes(f["dep"]) is not None else 9999))


def display_groups(flights, sector, month):
    """Ordered [(airline, [flight,...])] for a sector, <=N per airline (spread)."""
    by_airline = {}
    for (s, a, _fk), f in flights.items():
        if s != sector:
            continue
        # only show flights present in the current month
        if not any(month_of(p["date"]) == month and p["price"] is not None for p in f["pts"]):
            continue
        by_airline.setdefault(a, []).append(f)
    order = sorted(by_airline, key=lambda a: min((minutes(f["dep"]) or 9999) for f in by_airline[a]))
    return [(a, _spread_pick(by_airline[a], config.MAX_PER_AIRLINE_DISPLAY)) for a in order]


# --------------------------------------------------------------------------- #
# period helpers (month-over-month, quarter-over-quarter)
# --------------------------------------------------------------------------- #
def months_back(ym, k):
    y, m = int(ym[:4]), int(ym[5:7])
    m -= k
    while m <= 0:
        m += 12
        y -= 1
    return f"{y:04d}-{m:02d}"


def quarter_of(ym):
    return (int(ym[:4]), (int(ym[5:7]) - 1) // 3 + 1)


def quarter_months(year, q):
    s = (q - 1) * 3 + 1
    return [f"{year:04d}-{s+i:02d}" for i in range(3)]


def prev_quarter(year, q):
    return (year - 1, 4) if q == 1 else (year, q - 1)


def build_periods(month):
    lm = months_back(month, 1)
    lm2 = months_back(month, 2)
    y, q = quarter_of(month)
    py, pq = prev_quarter(y, q)
    return {
        "tm": month, "lm": lm, "lm2": lm2,
        "tq": set(quarter_months(y, q)), "lq": set(quarter_months(py, pq)),
        "tm_l": month_label(month), "lm_l": month_label(lm), "lm2_l": month_label(lm2),
        "tq_l": f"Q{q} {y}", "lq_l": f"Q{pq} {py}",
    }


def index_changes(idx, P):
    """[(label, % change)] for the three period comparisons of one index series."""
    return [
        (f"{P['lm_l']} vs {P['lm2_l']}", A.pct(A.period_mean(idx, {P['lm']}), A.period_mean(idx, {P['lm2']}))),
        (f"{P['tm_l']} vs {P['lm_l']}", A.pct(A.period_mean(idx, {P['tm']}), A.period_mean(idx, {P['lm']}))),
        (f"{P['tq_l']} vs {P['lq_l']}", A.pct(A.period_mean(idx, P['tq']), A.period_mean(idx, P['lq']))),
    ]


# --------------------------------------------------------------------------- #
# period matrices
# --------------------------------------------------------------------------- #
def yield_matrix(fm, P):
    labels = [lbl for lbl, _v in index_changes({}, P)]
    head = "".join(f"<th class='num'>{escape(lbl)}</th>" for lbl in labels)
    body = []
    for sc_label, _secs in A.SCOPES:
        body.append(f"<tr class='air'><td colspan='{len(labels)+1}'>{sc_label}</td></tr>")
        for a in A.AIRLINES:
            cells = "".join(f"<td class='num'>{pct_html(v, good_up=False)}</td>"
                            for _l, v in index_changes(fm["ix"][(sc_label, a)], P))
            body.append(f"<tr><td class='rowlabel'>{escape(a or 'Overall')}</td>{cells}</tr>")
    return card("Yield change",
                "<div class='scrollx'><table><thead><tr><th>Airline</th>" + head +
                "</tr></thead><tbody>" + "".join(body) + "</tbody></table></div>",
                "like-for-like fare index · ▲ = fares higher · season drives most month-on-month moves")


def pct_matrix(rows, P, section, title, note):
    """Per-airline % metric (load factor / on-time): this month, last month, last quarter."""
    all_air = sorted({r["item"] for r in rows if r["section"] == section})
    periods = [("This month", {P["tm"]}, P["tm_l"]),
               ("Last month", {P["lm"]}, P["lm_l"]),
               ("Last quarter", P["lq"], P["lq_l"])]
    head = "".join(f"<th class='num'>{escape(lbl)}<span class='hsub'>{escape(pl)}</span></th>"
                   for lbl, _m, pl in periods)

    def cell(item, months):
        if item == "__ALL__":
            vs = [v for a in all_air for v in [A.av_avg(rows, section, a, months)] if v is not None]
            v = sum(vs) / len(vs) if vs else None
        else:
            v = A.av_avg(rows, section, item, months)
        return f"<td class='num'>{v:.1f}%</td>" if v is not None else "<td class='num muted'>—</td>"

    body = [f"<tr><td class='rowlabel'>{escape(a)}</td>" + "".join(cell(a, m) for _l, m, _p in periods) + "</tr>"
            for a in config.FEATURED_AIRLINES]
    body.append("<tr><td class='rowlabel'>Overall industry</td>"
                + "".join(cell("__ALL__", m) for _l, m, _p in periods) + "</tr>")
    return card(f"{title} <span class='chip'>civilaviation.gov.in</span>",
                "<div class='scrollx'><table><thead><tr><th>Airline</th>" + head +
                "</tr></thead><tbody>" + "".join(body) + "</tbody></table></div>", note, "aviation")


def traffic_matrix(rows, P, metrics, title, note):
    """metrics: [(section, item, label)] - latest day, month and quarter averages."""
    def v(x):
        return ind(x) if x is not None else "—"

    body = []
    for section, item, label in metrics:
        tm = A.av_avg(rows, section, item, {P["tm"]})
        lm = A.av_avg(rows, section, item, {P["lm"]})
        tq = A.av_avg(rows, section, item, P["tq"])
        lq = A.av_avg(rows, section, item, P["lq"])
        latest = A.av_latest(rows, section, item)
        lastval = latest["val"] if latest else None
        lastday = latest["dt"].strftime("%d %b") if latest else ""
        body.append(
            f"<tr><td class='rowlabel'>{label}</td>"
            f"<td class='num'>{v(lastval)} <span class='sub2'>{lastday}</span><br>{pct_html(A.pct(lastval, tm))}</td>"
            f"<td class='num'>{v(tm)}<br>{pct_html(A.pct(tm, lm))}</td>"
            f"<td class='num muted'>{v(lm)}</td>"
            f"<td class='num'>{v(tq)}<br>{pct_html(A.pct(tq, lq))}</td>"
            f"<td class='num muted'>{v(lq)}</td></tr>")
    head = (f"<th class='num'>Latest day<span class='hsub'>vs {P['tm_l']} avg</span></th>"
            f"<th class='num'>{P['tm_l']}<span class='hsub'>vs {P['lm_l']}</span></th>"
            f"<th class='num'>{P['lm_l']}</th>"
            f"<th class='num'>{P['tq_l']}<span class='hsub'>vs {P['lq_l']}</span></th>"
            f"<th class='num'>{P['lq_l']}</th>")
    return card(f"{title} <span class='chip'>civilaviation.gov.in</span>",
                "<div class='scrollx'><table><thead><tr><th>Metric</th>" + head +
                "</tr></thead><tbody>" + "".join(body) + "</tbody></table></div>", note)


def with_pax_per_departure(rows):
    """Add a derived 'Pax per departure' series (departing pax / departing flights)."""
    by = defaultdict(dict)
    for r in rows:
        if r["item"] in ("Departing Pax", "Departing flights"):
            by[(r["section"], r["dt"])][r["item"]] = r
    extra = []
    for m in by.values():
        if len(m) == 2 and m["Departing flights"]["val"]:
            base = m["Departing Pax"]
            extra.append({**base, "item": "Pax per departure",
                          "val": base["val"] / m["Departing flights"]["val"]})
    return rows + extra


# --------------------------------------------------------------------------- #
# top of page: health, stale banner, signals
# --------------------------------------------------------------------------- #
def health_strip(hl):
    def cell(value, label, warn=False):
        return f"<div class='hcell{' warn' if warn else ''}'><b>{value}</b><span>{label}</span></div>"
    last_av = hl["last_av"].strftime("%d %b") if hl["last_av"] else "—"
    cells = [
        cell(f"{hl['fare_days_30']}/30", "days with fares, last 30", hl["fare_days_30"] < 20),
        cell(f"{hl['av_days_30']}/30", "days with aviation data, last 30", hl["av_days_30"] < 20),
        cell(f"{hl['searches_month']}/250", "SerpApi searches this month", hl["searches_month"] > 225),
        cell(last_av, "latest aviation report"),
        cell(str(hl["repeats"]), "stale govt values excluded"),
    ]
    alerts = sum(len(m) for _a, m in hl["alerts"])
    cells.append(cell("OK" if not alerts else f"{alerts} gap(s)", "airline coverage today", bool(alerts)))
    return "<div class='health'>" + "".join(cells) + "</div>"


AVIATION_STALE_DAYS = 6   # normal source lag is 1-3 days; a broken scraper pushes this to weeks


def aviation_staleness(av_rows, ref_date=None):
    """(days_old, 'd Mon YYYY') for the newest aviation report_date, or (None, None)."""
    ref_date = ref_date or dt.date.today()
    dates = [r["dt"].date() for r in av_rows if r.get("dt")]
    if not dates:
        return None, None
    latest = max(dates)
    return (ref_date - latest).days, latest.strftime("%d %b %Y").lstrip("0")


def aviation_banner(days_old, label):
    """A visible warning when national-aviation data has gone stale (scraper failing
    or the source stopped updating). Returns '' when the data is fresh."""
    if days_old is None:
        msg = ("No national-aviation data has been captured yet. "
               "The civilaviation.gov.in dashboard scraper may need attention.")
    elif days_old > AVIATION_STALE_DAYS:
        msg = (f"National-aviation data is {days_old} days old (latest report: {label}). "
               "The civilaviation.gov.in dashboard may have changed or the scraper may be "
               "failing — fares are unaffected.")
    else:
        return ""
    return f"<div class='stalebanner'>⚠ {escape(msg)}</div>"


def signals_card(sigs):
    if not sigs:
        return ""
    items = "".join(f"<li class='sig-{tone}'>{escape(text)}</li>" for tone, text in sigs)
    return card("What changed", f"<ul class='signals'>{items}</ul>",
                "rolling 7-day windows · fares red when higher", "signalcard")


# --------------------------------------------------------------------------- #
# charts
# --------------------------------------------------------------------------- #
AIR_CLS = {"IndiGo": "s1", "Air India": "s2", None: "s3"}


def _series(idx, name, cls, dash=False):
    return {"name": name, "cls": cls, "dash": dash, "points": [(w.toordinal(), v) for w, v in sorted(idx.items())]}


def index_charts(fm):
    weeks = sorted(fm["weekly"])
    ticks = month_ticks(weeks)
    panels = []
    for label in ("Domestic", "International"):
        series = [_series(fm["ix"][(label, a)], a or "All", AIR_CLS[a], dash=a is None) for a in A.AIRLINES]
        chart = line_chart(series, x_ticks=ticks, ref=100, max_gap=8, width=520, height=220,
                           label_w=112, title=f"{label} fare index")
        panels.append(f"<div><div class='panel-t'>{label}</div><div class='chartwrap'>{chart}</div></div>")
    gap_note = "".join(f" {a} was largely missing from Google Flights {A.d(s):%d %b}–{A.d(e):%d %b}; "
                       "its line breaks there rather than guess." for a, s, e, _n in A.coverage_gaps(fm["rows"]))
    return card("Fare index",
                f"<div class='grid2'>{''.join(panels)}</div>"
                "<p class='cnote'>Weekly, first week = 100. Same flights week to week, prices adjusted for "
                "travel weekday, routes weighted equally. Last point is the week so far." + escape(gap_note) + "</p>",
                "like-for-like · IndiGo vs Air India")


def gap_chart(fm):
    pts = {"name": "Domestic avg", "cls": "s2",
           "points": [(w.toordinal(), v) for w, v in sorted(fm["gap_dom"].items())]}
    chart = line_chart([pts], x_ticks=month_ticks(sorted(fm["weekly"])), ref=0, max_gap=8, width=760,
                       height=200, y_fmt=lambda v: f"{v:+.0f}%", title="Air India fare premium over IndiGo")
    rows = []
    for s in A.ALL:
        g = fm["gap_route"].get(s, {})
        if not g:
            continue
        ws = sorted(g)
        four = g[ws[-5]] if len(ws) >= 5 else None
        rows.append(f"<tr><td class='rowlabel'>{escape(A.NAME_OF[s])}</td><td class='num'>{g[ws[-1]]:+.1f}%</td>"
                    f"<td class='num muted'>{'' if four is None else f'{four:+.1f}%'}</td></tr>")
    table = ("<div class='scrollx'><table><thead><tr><th>Route</th><th class='num'>Latest week</th>"
             "<th class='num'>4 weeks earlier</th></tr></thead><tbody>" + "".join(rows) + "</tbody></table></div>")
    return card("Air India vs IndiGo",
                f"<div class='chartwrap'>{chart}</div>{table}"
                "<p class='cnote'>Air India's median weekday-adjusted fare vs IndiGo's on the same route and week. "
                "Positive = Air India dearer.</p>", "pricing gap, %")


def plf_vs_fares_chart(fm, av_rows):
    plf = A.av_weekly(av_rows, "Passenger Load Factor", "IndiGo")
    ix = fm["ix"][("Domestic", "IndiGo")]
    allw = sorted(set(plf) | set(ix))
    if not allw:
        return ""
    dom = (allw[0].toordinal(), allw[-1].toordinal())
    ticks = month_ticks(allw)
    c1 = line_chart([_series(plf, "Load factor", "s1")], x_ticks=ticks, x_domain=dom, max_gap=8, width=760,
                    height=170, y_fmt=lambda v: f"{v:.0f}%", title="IndiGo load factor, weekly")
    c2 = line_chart([_series(ix, "Fare index", "s1")], x_ticks=ticks, x_domain=dom, ref=100, max_gap=8,
                    width=760, height=170, title="IndiGo domestic fare index, weekly")
    return card("IndiGo: load factor next to fares",
                f"<div class='panel-t'>Load factor (MoCA, weekly average)</div><div class='chartwrap'>{c1}</div>"
                f"<div class='panel-t'>Domestic fare index (like-for-like)</div><div class='chartwrap'>{c2}</div>",
                "fuller planes usually come with firmer fares")


def booking_curve_card(curves, premium):
    if not curves:
        body = ("<div class='chartempty'>Builds from the next capture: every search now saves Google's ~60-day "
                "price history for its travel date.</div>")
    else:
        cls = {"Domestic": "s3", "International": "s5"}
        series = [{"name": f"{g} ({c['n']})", "cls": cls.get(g, "s4"),
                   "points": [(-lead, v) for lead, v in c["points"]]} for g, c in curves.items()]
        ticks = [(-x, f"{x}d") for x in (60, 45, 30, 14, 7, 3)]
        body = "<div class='chartwrap'>" + line_chart(series, x_ticks=ticks, ref=100, width=760, height=230,
                                                       label_w=180, title="Booking curve") + "</div>"
    rows = []
    for s, p in premium.items():
        last = p["by_date"][-1] if p["by_date"] else None
        rows.append(f"<tr><td class='rowlabel'>{escape(A.NAME_OF[s])}</td>"
                    f"<td class='num'>{pct_html(last[1], good_up=False) if last else '—'}"
                    f"{f' <span class=sub2>{A.d(last[0]):%d %b} · {last[2]} flights</span>' if last else ''}</td>"
                    f"<td class='num'>{pct_html(p['median'], good_up=False)} <span class='sub2'>{len(p['by_date'])} dates</span></td></tr>")
    table = ("<div class='scrollx'><table><thead><tr><th>Close-in premium</th><th class='num'>Latest travel date</th>"
             "<th class='num'>Median, all dates</th></tr></thead><tbody>" + "".join(rows) + "</tbody></table></div>"
             if rows else "")
    return card("Booking curve", body + table +
                "<p class='cnote'>Curve: Google's daily cheapest fare for each searched travel date, indexed to "
                "14 days before departure = 100 (median across travel dates; count in brackets). "
                "Close-in premium: the same flights priced 3 days out vs 14 days out.</p>",
                "how fares move as departure approaches")


def season_card(google):
    if not google:
        return card("Season check", "<div class='chartempty'>Builds from the next capture: each search now saves "
                    "Google's verdict and typical price range for that trip.</div>", "vs Google's typical fare")
    rows = []
    for s in A.ALL:
        g = google.get(s)
        if not g:
            continue
        lvl = g["level"] or "—"
        rng = f"{inr(g['low'])}–{inr(g['high'])}" if g["low"] and g["high"] else "—"
        rows.append(f"<tr><td class='rowlabel'>{escape(A.NAME_OF[s])}</td>"
                    f"<td><span class='lvl {escape(lvl)}'>{escape(lvl)}</span></td>"
                    f"<td class='num'>{inr(g['lowest']) if g['lowest'] else '—'}</td><td class='num muted'>{rng}</td>"
                    f"<td class='num'>{pct_html(g['vs_mid'], good_up=False)}</td>"
                    f"<td class='num muted'>{g['share_high']:.0%} <span class='sub2'>of {min(g['n'], 30)}</span></td></tr>")
    return card("Season check",
                "<div class='scrollx'><table><thead><tr><th>Route</th><th>Google says</th>"
                "<th class='num'>Cheapest now</th><th class='num'>Typical range</th><th class='num'>vs typical</th>"
                "<th class='num'>Rated high</th></tr></thead><tbody>" + "".join(rows) + "</tbody></table></div>"
                "<p class='cnote'>Google's own verdict for each route at this time of year, so it already "
                "allows for seasonality — a cleaner read on pricing than month-on-month changes. "
                "'Rated high' = share of the last 30 captures.</p>",
                "season-adjusted read")


# --------------------------------------------------------------------------- #
# per-route tables
# --------------------------------------------------------------------------- #
def sector_table(sec, flights, month, fm, google):
    groups = display_groups(flights, sec["sector"], month)
    badge = "" if sec["scope"] == "domestic" else "<span class='chip'>international</span>"
    if sec.get("max_stops", 0) > 0:
        badge += " <span class='chip alt'>incl. 1-stop</span>"
    g = google.get(sec["sector"])
    if g and g["level"]:
        badge += f" <span class='lvl {escape(g['level'])}'>Google: {escape(g['level'])}</span>"
    spark = ""
    if fm:
        series = [_series(fm["route_ix"][(sec["sector"], a)], a, AIR_CLS[a]) for a in config.FEATURED_AIRLINES]
        sl = sparkline(series)
        if sl:
            spark = (f"<div class='routespark'>{sl}<span class='sub2'>index, weekly · "
                     "<b class='t1'>IndiGo</b> · <b class='t2'>Air India</b></span></div>")
    body = []
    if not groups:
        body.append("<tr><td colspan='4' class='muted'>No flights captured yet</td></tr>")
    for airline, fl in groups:
        body.append(f"<tr class='air'><td colspan='4'><span class='dot'></span>{escape(airline)}</td></tr>")
        for f in fl:
            avg, last, pct, n = flight_stats(f["pts"], month)
            stops = "<span class='stopbadge'>1 stop</span>" if f["stops"] else ""
            fno = escape(f["fno"] or "—")
            avg_c = inr(avg) if avg is not None else "—"
            last_c = (inr(last) + " " + pct_html(pct, good_up=False)) if last is not None else "—"
            body.append(
                f"<tr><td class='rowlabel'>{fno}{stops}</td>"
                f"<td class='muted num'>{escape(f['dep'] or '')}</td>"
                f"<td class='num'>{avg_c}</td><td class='num'>{last_c}</td></tr>"
            )
    ml = month_label(month)
    return (
        f"<div class='card'><h3>{escape(sec['name'])} {badge}</h3>{spark}"
        f"<div class='scrollx'><table><thead><tr><th>Flight</th><th class='num'>Dep</th>"
        f"<th class='num'>Avg · {ml}</th><th class='num'>Latest <span class='hsub'>(vs avg)</span></th>"
        f"</tr></thead><tbody>{''.join(body)}</tbody></table></div></div>"
    )


# --------------------------------------------------------------------------- #
# aviation detail panel + summaries (also used by the Excel export)
# --------------------------------------------------------------------------- #
def aviation_summary():
    """{section: {month, month_name, avg: {item: month average}}} for each section's
    latest month, stale repeats excluded."""
    rows = A.aviation_rows()
    if not rows:
        return None
    sections = {}
    for section in sorted({r["section"] for r in rows}):
        month = max(r["dt"] for r in rows if r["section"] == section).strftime("%Y-%m")
        items = defaultdict(list)
        for r in rows:
            if r["section"] == section and r["rmonth"] == month:
                items[r["item"]].append(r["val"])
        sections[section] = {"month": month, "month_name": month_label(month),
                             "avg": {it: sum(v) / len(v) for it, v in items.items()}}
    return sections


def aviation_section(av):
    if not av:
        return ""
    lf = av.get("Passenger Load Factor", {})
    body = []
    for a, v in sorted(lf.get("avg", {}).items()):
        if v is None:
            continue
        bar = min(max(v, 0), 100)
        body.append(f"<tr><td class='rowlabel'>{escape(a)}</td><td class='num'>{v:.1f}%</td>"
                    f"<td class='barcell'><span class='bar'><i style='width:{bar:.0f}%'></i></span></td></tr>")
    return card("All airlines' load factor <span class='chip'>civilaviation.gov.in</span>",
                "<table class='lftable'><thead><tr><th>Airline</th><th class='num'>Load factor</th><th></th></tr></thead>"
                f"<tbody>{''.join(body) or '<tr><td colspan=3 class=muted>No data yet</td></tr>'}</tbody></table>",
                f"month-to-date average, {escape(lf.get('month_name', '—'))}", "aviation")


def fare_summary_rows():
    flights, capture_dates, _meta = load()
    month = month_of(capture_dates[-1]) if capture_dates else None
    out = []
    for sec in config.SECTORS:
        for airline, fl in display_groups(flights, sec["sector"], month):
            for f in fl:
                avg, last, pct, n = flight_stats(f["pts"], month)
                out.append({
                    "month": month, "route": A.NAME_OF[sec["sector"]], "scope": sec["scope"],
                    "airline": airline, "flight": f["fno"], "dep_time": f["dep"], "stops": f["stops"],
                    "avg_price": round(avg, 2) if avg is not None else None,
                    "last_price": last, "pct_vs_avg": round(pct, 2) if pct is not None else None,
                    "samples": n,
                })
    return out


def aviation_summary_rows():
    av = aviation_summary()
    if not av:
        return []
    return [{"month": blk["month"], "section": section, "item": item,
             "avg": round(v, 2) if v is not None else None}
            for section, blk in av.items() for item, v in blk["avg"].items()]


TRAFFIC = [("Domestic traffic", "Departing flights", "Domestic departures / day"),
           ("International traffic", "Departing flights", "International departures / day")]
PAX = [("Domestic traffic", "Departing Pax", "Domestic passengers / day"),
       ("International traffic", "Departing Pax", "International passengers / day"),
       ("Domestic traffic", "Pax per departure", "Domestic passengers per departure"),
       ("International traffic", "Pax per departure", "International passengers per departure")]


def period_analytics_blocks():
    """The period tables as plain-value blocks for Excel: list of
    (title, header_list, [row_lists]). Mirrors the dashboard period tables."""
    _f, capture_dates, _m = load()
    month = month_of(capture_dates[-1]) if capture_dates else None
    fm = A.fare_model()
    if not month or not fm:
        return []
    P = build_periods(month)
    rows_av = with_pax_per_departure(A.aviation_rows())
    blocks = []

    def R(x, d=1):
        return round(x, d) if x is not None else None

    labels = [lbl for lbl, _v in index_changes({}, P)]
    ydata = [[sc, a or "Overall"] + [R(v, 2) for _l, v in index_changes(fm["ix"][(sc, a)], P)]
             for sc, _s in A.SCOPES for a in A.AIRLINES]
    blocks.append(("YIELD CHANGE — like-for-like fare index, % (+ = fares higher)",
                   ["Scope", "Airline"] + [f"{lbl} (%)" for lbl in labels], ydata))

    for section, title in (("Passenger Load Factor", "LOAD FACTOR"), ("On Time Performance", "ON-TIME PERFORMANCE")):
        all_air = sorted({r["item"] for r in rows_av if r["section"] == section})

        def val(item, months, section=section, all_air=all_air):
            if item == "__ALL__":
                vs = [v for a in all_air for v in [A.av_avg(rows_av, section, a, months)] if v is not None]
                return R(sum(vs) / len(vs)) if vs else None
            return R(A.av_avg(rows_av, section, item, months))

        data = [[a, val(a, {P["tm"]}), val(a, {P["lm"]}), val(a, P["lq"])] for a in config.FEATURED_AIRLINES]
        data.append(["Overall industry", val("__ALL__", {P["tm"]}), val("__ALL__", {P["lm"]}), val("__ALL__", P["lq"])])
        blocks.append((f"{title} — monthly / quarterly average (%)",
                       ["Airline", f"This month {P['tm_l']} (%)", f"Last month {P['lm_l']} (%)",
                        f"Last quarter {P['lq_l']} (%)"], data))

    for title, metrics in (("DAILY DEPARTURES — flights per day", TRAFFIC), ("PASSENGERS — per day", PAX)):
        data = []
        for section, item, label in metrics:
            tm = A.av_avg(rows_av, section, item, {P["tm"]})
            lm = A.av_avg(rows_av, section, item, {P["lm"]})
            tq = A.av_avg(rows_av, section, item, P["tq"])
            lq = A.av_avg(rows_av, section, item, P["lq"])
            lt = A.av_latest(rows_av, section, item)
            lv = lt["val"] if lt else None
            data.append([label, R(lv, 0), R(A.pct(lv, tm)), R(tm, 0), R(A.pct(tm, lm)), R(lm, 0),
                         R(tq, 0), R(A.pct(tq, lq)), R(lq, 0)])
        blocks.append((title, ["Metric", "Latest day", f"vs {P['tm_l']} avg (%)", f"{P['tm_l']} avg",
                               f"MoM vs {P['lm_l']} (%)", f"{P['lm_l']} avg", f"{P['tq_l']} avg",
                               f"QoQ vs {P['lq_l']} (%)", f"{P['lq_l']} avg"], data))
    return blocks


# --------------------------------------------------------------------------- #
# render
# --------------------------------------------------------------------------- #
def render():
    flights, capture_dates, meta = load()
    latest = capture_dates[-1] if capture_dates else None
    month = month_of(latest)
    ml = month_label(month)
    generated = dt.datetime.now().strftime("%d %b %Y %H:%M")

    latest_disp = "—"
    if latest:
        latest_disp = dt.date.fromisoformat(latest).strftime("%d %b %Y")

    n_daily = sum(s.get("every", "daily") == "daily" for s in config.SECTORS)
    n_rot = len(config.SECTORS) - n_daily
    fm = A.fare_model()
    google = A.google_checks()
    curves = A.booking_curves()
    premium = A.close_in_premium()
    av_all = A.aviation_rows(include_repeats=True)
    av_rows = A.aviation_rows()
    hl = A.health(fm, av_all)

    banner_html = aviation_banner(*aviation_staleness(av_rows))
    signals_html = signals_card(A.signals(fm, google, curves, premium, av_rows, hl))

    if latest:
        tables = "".join(sector_table(sec, flights, month, fm, google) for sec in config.SECTORS)
    else:
        tables = "<div class='empty'>No captures yet. The first run will populate the dashboard.</div>"

    P = build_periods(month) if month else None
    days_tm = sum(1 for d in capture_dates if month_of(d) == month)
    rows_px = with_pax_per_departure(av_rows)
    if P and fm:
        period_html = (
            yield_matrix(fm, P)
            + pct_matrix(av_rows, P, "Passenger Load Factor", "Load factor", "monthly / quarterly average, %")
            + pct_matrix(av_rows, P, "On Time Performance", "On-time performance", "monthly / quarterly average, %")
            + traffic_matrix(av_rows, P, TRAFFIC, "Daily departures", "flights per day")
            + traffic_matrix(rows_px, P, PAX, "Passengers", "departing passengers per day")
            + f"<p class='pnote'>{escape(P['tm_l'])} and {escape(P['tq_l'])} are month-/quarter-to-date "
              f"(partial — {days_tm} fare-capture day(s) so far). Load factor and on-time have no "
              "domestic/international split in the source data; stale repeated values are excluded.</p>"
        )
        charts_top = index_charts(fm)
        charts_mid = booking_curve_card(curves, premium) + gap_chart(fm) + plf_vs_fares_chart(fm, av_rows)
    else:
        period_html = charts_top = charts_mid = ""

    gaps = A.coverage_gaps(fm["rows"]) if fm else []
    gap_txt = "".join(f" {a} was largely missing from Google Flights results {A.d(s):%d %b}–{A.d(e):%d %b} "
                      f"({n} capture days), so its numbers for that stretch rest on few flights."
                      for a, s, e, n in gaps)

    html = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Flight Fare Tracker</title>
<style>
  :root {{ color-scheme: light;
    --plane:#f4f5f3; --card:#ffffff; --card2:#fbfbfa; --ink:#0b0b0b; --ink2:#52514e;
    --muted:#898781; --grid:#e8e7e1; --line:#e6e5df; --border:rgba(11,11,11,0.09);
    --accent:#2a78d6; --accent-wash:#eef4fc; --pos:#006300; --neg:#d03b3b; --warn:#b06d00;
    --s1:#2a78d6; --s2:#eb6834; --s3:#6f6e69; --s4:#1a9e8f; --s5:#8a5cd6;
    --shadow:0 1px 2px rgba(11,11,11,.04), 0 4px 16px rgba(11,11,11,.05); }}
  @media (prefers-color-scheme: dark) {{ :root:where(:not([data-theme="light"])) {{ color-scheme:dark;
    --plane:#0d0d0d; --card:#171716; --card2:#131312; --ink:#fff; --ink2:#c3c2b7;
    --muted:#8f8e86; --grid:#2a2a28; --line:#262623; --border:rgba(255,255,255,0.10);
    --accent:#3987e5; --accent-wash:#14243a; --pos:#0ca30c; --neg:#e66767; --warn:#ffb648;
    --s1:#3987e5; --s2:#f0824f; --s3:#b5b4ab; --s4:#35b9a9; --s5:#a585e6;
    --shadow:0 1px 2px rgba(0,0,0,.4); }} }}
  :root[data-theme="dark"] {{ color-scheme:dark;
    --plane:#0d0d0d; --card:#171716; --card2:#131312; --ink:#fff; --ink2:#c3c2b7;
    --muted:#8f8e86; --grid:#2a2a28; --line:#262623; --border:rgba(255,255,255,0.10);
    --accent:#3987e5; --accent-wash:#14243a; --pos:#0ca30c; --neg:#e66767; --warn:#ffb648;
    --s1:#3987e5; --s2:#f0824f; --s3:#b5b4ab; --s4:#35b9a9; --s5:#a585e6;
    --shadow:0 1px 2px rgba(0,0,0,.4); }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; background:var(--plane); color:var(--ink);
    font:15px/1.55 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif; -webkit-font-smoothing:antialiased; }}
  .wrap {{ max-width:1080px; margin:0 auto; padding:30px 16px 64px; }}
  .num {{ font-variant-numeric:tabular-nums; }}
  h1 {{ margin:0; font-size:27px; letter-spacing:-.02em; }}
  h2 {{ font-size:18px; margin:30px 0 12px; letter-spacing:-.01em; }}
  .sub {{ color:var(--ink2); font-size:14.5px; margin:8px 0 0; max-width:820px; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:16px; padding:18px 20px; margin-bottom:16px; box-shadow:var(--shadow); }}
  .card h3 {{ margin:0 0 14px; font-size:16.5px; letter-spacing:-.01em; display:flex; align-items:center; gap:9px; flex-wrap:wrap; }}
  table {{ width:100%; border-collapse:collapse; font-size:13.5px; }}
  th,td {{ text-align:right; padding:9px 10px; border-bottom:1px solid var(--line); white-space:nowrap; }}
  th:first-child, td:first-child {{ text-align:left; }}
  thead th {{ color:var(--muted); font-weight:600; font-size:11.5px; text-transform:uppercase; letter-spacing:.03em; border-bottom:1px solid var(--grid); }}
  th .hsub {{ display:block; text-transform:none; letter-spacing:0; font-weight:500; color:var(--muted); }}
  .scrollx, .chartwrap {{ overflow-x:auto; -webkit-overflow-scrolling:touch; }}
  .hnote {{ font-weight:500; text-transform:none; letter-spacing:0; color:var(--muted); font-size:11.5px; }}
  .sub2 {{ font-size:10.5px; color:var(--muted); font-weight:400; }}
  .pnote, .cnote {{ color:var(--muted); font-size:12px; margin:8px 0 0; line-height:1.6; }}
  .pnote {{ margin:2px 0 20px; }}
  tbody tr:last-child td {{ border-bottom:none; }}
  td.rowlabel {{ font-weight:600; }}
  tr.air td {{ background:var(--card2); font-weight:700; font-size:12.5px; text-transform:uppercase; letter-spacing:.01em; color:var(--ink2); }}
  tr.air .dot {{ display:inline-block; width:7px; height:7px; border-radius:50%; background:var(--accent); margin-right:8px; vertical-align:1px; }}
  td.muted, .muted {{ color:var(--muted); font-weight:400; }}
  .pos {{ color:var(--pos); font-weight:600; }} .neg {{ color:var(--neg); font-weight:600; }}
  .flat {{ color:var(--muted); }}
  .chip {{ font-size:10.5px; font-weight:600; color:var(--accent); background:var(--accent-wash); padding:3px 9px; border-radius:999px; text-transform:uppercase; letter-spacing:.03em; }}
  .chip.alt {{ color:var(--ink2); background:var(--card2); }}
  .lvl {{ font-size:10.5px; font-weight:700; padding:3px 9px; border-radius:999px; text-transform:uppercase; letter-spacing:.03em; color:var(--ink2); background:var(--card2); border:1px solid var(--border); }}
  .lvl.high {{ color:var(--neg); }} .lvl.low {{ color:var(--pos); }}
  .stopbadge {{ font-size:10px; font-weight:600; color:var(--ink2); background:var(--card2); border:1px solid var(--border); padding:1px 6px; border-radius:6px; margin-left:8px; }}
  .empty, .chartempty {{ color:var(--muted); padding:28px 0; text-align:center; font-size:13px; }}
  .stalebanner {{ background:#fff6e6; color:#8a5a00; border:1px solid #f0c879; border-radius:12px;
    padding:12px 16px; margin:14px 0 0; font-size:13.5px; font-weight:600; line-height:1.5; }}
  @media (prefers-color-scheme: dark) {{ :root:where(:not([data-theme="light"])) .stalebanner {{
    background:#2a2210; color:#ffcf6b; border-color:#5c4a1e; }} }}
  :root[data-theme="dark"] .stalebanner {{ background:#2a2210; color:#ffcf6b; border-color:#5c4a1e; }}
  .health {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(150px,1fr)); gap:10px; margin:18px 0 0; }}
  .hcell {{ background:var(--card); border:1px solid var(--border); border-radius:12px; padding:10px 12px; }}
  .hcell b {{ display:block; font-size:17px; font-variant-numeric:tabular-nums; }}
  .hcell span {{ font-size:11.5px; color:var(--muted); }}
  .hcell.warn b {{ color:var(--warn); }}
  .signalcard {{ margin-top:16px; }}
  .signals {{ margin:0; padding:0; }}
  .signals li {{ list-style:none; position:relative; padding:8px 0 8px 22px; border-bottom:1px solid var(--line); font-size:14px; }}
  .signals li:last-child {{ border-bottom:none; }}
  .signals li::before {{ content:""; position:absolute; left:4px; top:16px; width:8px; height:8px; border-radius:50%; background:var(--accent); }}
  .signals li.sig-neg::before {{ background:var(--neg); }} .signals li.sig-pos::before {{ background:var(--pos); }}
  .signals li.sig-alert {{ font-weight:600; color:var(--warn); }} .signals li.sig-alert::before {{ background:var(--warn); }}
  .grid2 {{ display:grid; grid-template-columns:1fr 1fr; gap:18px; }}
  @media (max-width:860px) {{ .grid2 {{ grid-template-columns:1fr; }} }}
  .panel-t {{ font-size:12px; font-weight:700; text-transform:uppercase; letter-spacing:.04em; color:var(--ink2); margin:4px 0 6px; }}
  svg.chart {{ width:100%; height:auto; display:block; min-width:440px; }}
  svg.spark {{ width:132px; height:30px; vertical-align:middle; }}
  .routespark {{ display:flex; align-items:center; gap:10px; margin:-6px 0 8px; }}
  .ch-line {{ fill:none; stroke-width:2; stroke-linejoin:round; stroke-linecap:round; }}
  .ch-dash {{ stroke-dasharray:5 4; stroke-width:1.6; }}
  .ch-grid {{ stroke:var(--grid); stroke-width:1; }}
  .ch-ref {{ stroke:var(--muted); stroke-width:1; stroke-dasharray:3 3; }}
  .ch-lbl {{ fill:var(--muted); font-size:11px; }}
  .ch-end {{ font-size:11.5px; font-weight:600; }}
  path.s1 {{ stroke:var(--s1); }} circle.s1, text.s1 {{ fill:var(--s1); }}
  path.s2 {{ stroke:var(--s2); }} circle.s2, text.s2 {{ fill:var(--s2); }}
  path.s3 {{ stroke:var(--s3); }} circle.s3, text.s3 {{ fill:var(--s3); }}
  path.s4 {{ stroke:var(--s4); }} circle.s4, text.s4 {{ fill:var(--s4); }}
  path.s5 {{ stroke:var(--s5); }} circle.s5, text.s5 {{ fill:var(--s5); }}
  .t1 {{ color:var(--s1); }} .t2 {{ color:var(--s2); }}
  .aviation {{ border-color:var(--accent); }}
  .barcell {{ width:36%; }} .bar {{ display:block; height:7px; background:var(--line); border-radius:99px; overflow:hidden; }}
  .bar i {{ display:block; height:100%; background:var(--accent); border-radius:99px; }}
  .downloads {{ display:flex; gap:12px; flex-wrap:wrap; margin:26px 0 8px; }}
  .downloads a {{ display:inline-flex; align-items:center; gap:8px; background:var(--card); border:1px solid var(--border); border-radius:11px; padding:11px 18px; color:var(--accent); text-decoration:none; font-size:13.5px; font-weight:600; box-shadow:var(--shadow); }}
  .downloads a:hover {{ border-color:var(--accent); }}
  footer {{ color:var(--muted); font-size:12px; margin-top:22px; line-height:1.7; }}
  footer p {{ margin:0 0 8px; }}
</style></head>
<body><div class="wrap">
  <header>
    <h1>✈️ Flight Fare Tracker</h1>
    <p class="sub">{n_daily} routes daily + {n_rot} international routes in rotation · booking horizon +2 weeks, plus Delhi → Mumbai 3 days out. Fares from Google Flights;
    load factor, on-time, departures &amp; passengers from the Ministry of Civil Aviation.
    <b>Latest capture: {latest_disp}</b> · {days_tm} day(s) in {ml}.</p>
  </header>

  {health_strip(hl)}
  {banner_html}
  {signals_html}

  {charts_top}

  <h2>Period comparisons</h2>
  {period_html}

  {season_card(google)}
  {charts_mid}

  <h2>Routes</h2>
  {tables}

  {aviation_section(aviation_summary())}

  <div class="downloads">
    <a href="fares.xlsx" download>⬇︎ Download fares (Excel)</a>
    <a href="aviation.xlsx" download>⬇︎ Download aviation stats (Excel)</a>
  </div>
  <footer>
    <p><b>Method.</b> The fare index tracks the same flights week to week (geometric mean of their price changes); each price is divided by a
    travel-weekday factor (Sunday and Friday travel cost more) estimated from all captured fares; each route
    counts equally; weeks are chain-linked and a week with no matching flights is left as a gap. Monthly and
    quarterly figures average the weekly index. Signals compare the 7 days to the latest capture with the
    7 days before (or 4 weeks before).{escape(gap_txt)}</p>
    <p><b>Aviation.</b> MoCA shows only the previous day, so a missed day cannot be recovered. A value
    unchanged for 3+ report days in a row, or a whole card unchanged from the day before, is treated as a
    stale repeat and left out of averages.</p>
    <p>Fares: SerpAPI / Google Flights, in INR. Domestic + Dubai + Singapore are nonstop; London includes up
    to 1 stop. Aviation: Ministry of Civil Aviation daily dashboard. Generated {generated}.</p>
  </footer>
</div></body></html>"""

    with open(config.DASHBOARD_PATH, "w") as fh:
        fh.write(html)
    return config.DASHBOARD_PATH


if __name__ == "__main__":
    print("Wrote", render())
