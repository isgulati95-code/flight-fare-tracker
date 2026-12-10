#!/usr/bin/env python3
"""
Export captured data to Excel workbooks that download from the dashboard.

  fares.xlsx     - every captured flight (raw), the dashboard views, and the
                   analysis series (daily by route, weekly index, Google price
                   insights, booking curve, close-in premium)
  aviation.xlsx  - MoCA daily metrics (long + pivots), stale repeats flagged

Both are regenerated on each capture run so the download is always current.
"""

import os
import sqlite3
import statistics
from collections import defaultdict

from openpyxl import Workbook
from openpyxl.styles import Font, Alignment
from openpyxl.utils import get_column_letter

import config
import analytics as A

FARES_XLSX = "fares.xlsx"
AVIATION_XLSX = "aviation.xlsx"
AVIATION_DB = "aviation.db"


def _autosize(ws, max_width=42):
    for col in ws.columns:
        length = max((len(str(c.value)) for c in col if c.value is not None), default=8)
        ws.column_dimensions[get_column_letter(col[0].column)].width = min(length + 2, max_width)


def _header(ws, headers):
    ws.append(headers)
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.alignment = Alignment(horizontal="left")
    ws.freeze_panes = "A2"


def _sheet(wb, title, headers, rows):
    ws = wb.create_sheet(title)
    _header(ws, headers)
    for r in rows:
        ws.append(list(r))
    _autosize(ws)
    return ws


def _r(x, d=1):
    return round(x, d) if x is not None else None


def build_fares_excel(path=FARES_XLSX):
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    wb = Workbook()

    # Sheet 1: every captured flight (the full longitudinal raw dataset)
    ws = wb.active
    ws.title = "All fares"
    have = {r[1] for r in conn.execute("PRAGMA table_info(prices)")}
    cols = [c for c in ["captured_at", "capture_date", "sector", "origin", "destination",
                        "target_date", "horizon", "airline", "flight_number", "dep_time",
                        "arr_time", "duration_min", "stops", "price", "currency",
                        "airplane", "legroom", "often_delayed", "co2_kg", "source"] if c in have]
    _header(ws, cols)
    for r in conn.execute(f"SELECT {','.join(cols)} FROM prices ORDER BY capture_date, sector, horizon, dep_time"):
        ws.append([r[c] for c in cols])
    _autosize(ws)
    conn.close()

    # Sheet 2: the route tables (month-to-date avg / latest / % vs avg)
    from render_dashboard import fare_summary_rows, period_analytics_blocks
    scols = ["month", "route", "scope", "airline", "flight", "dep_time", "stops",
             "avg_price", "last_price", "pct_vs_avg", "samples"]
    _sheet(wb, "Dashboard", scols, ([r[c] for c in scols] for r in fare_summary_rows()))

    # Sheet 3: period analytics (MoM / QoQ), mirrors the dashboard tables
    ws3 = wb.create_sheet("Period analytics")
    rownum = 1
    for title, header, data in period_analytics_blocks():
        ws3.cell(row=rownum, column=1, value=title).font = Font(bold=True)
        rownum += 1
        for ci, h in enumerate(header, start=1):
            ws3.cell(row=rownum, column=ci, value=h).font = Font(bold=True)
        rownum += 1
        for drow in data:
            for ci, v in enumerate(drow, start=1):
                ws3.cell(row=rownum, column=ci, value=v)
            rownum += 1
        rownum += 1  # blank row between blocks
    _autosize(ws3)

    fm = A.fare_model()
    if fm:
        # Sheet 4: daily median fare per route (main horizon)
        acc = defaultdict(list)
        for r in fm["rows"]:
            acc[(r["capture_date"], r["sector"], r["airline"])].append(r["price"])
        days = sorted({k[0] for k in acc})
        daily = []
        for day in days:
            for s in A.ALL:
                allp = [p for (dd, ss, _a), v in acc.items() if dd == day and ss == s for p in v]
                if not allp:
                    continue
                med = {a: _r(statistics.median(acc[(day, s, a)]), 0) if acc.get((day, s, a)) else None
                       for a in config.FEATURED_AIRLINES}
                daily.append([day, A.NAME_OF[s], len(allp), _r(statistics.median(allp), 0)]
                             + [med[a] for a in config.FEATURED_AIRLINES])
        _sheet(wb, "Daily by route", ["capture_date", "route", "flights", "median_all"]
               + [f"median_{a}" for a in config.FEATURED_AIRLINES], daily)

        # Sheet 5: weekly like-for-like index, every cohort
        cohorts = [(f"{sc} · {a or 'All'}", fm["ix"][(sc, a)]) for sc, _s in A.SCOPES for a in A.AIRLINES]
        cohorts += [(f"{A.NAME_OF[s]} · {a or 'All'}", fm["route_ix"][(s, a)]) for s in A.ALL for a in A.AIRLINES]
        weeks = sorted(fm["weekly"])
        _sheet(wb, "Weekly index", ["week_starting"] + [n for n, _i in cohorts],
               ([w.isoformat()] + [_r(ix.get(w), 2) for _n, ix in cohorts] for w in weeks))

        # Sheet 6: Air India vs IndiGo gap
        _sheet(wb, "AI vs IndiGo gap", ["week_starting", "domestic_avg_%"] + [A.NAME_OF[s] for s in A.ALL],
               ([w.isoformat(), _r(fm["gap_dom"].get(w))] + [_r(fm["gap_route"].get(s, {}).get(w)) for s in A.ALL]
                for w in weeks))

    # Sheet 7-9: Google price insights, booking curve, close-in premium
    ins = A._table("SELECT * FROM price_insights ORDER BY capture_date, sector")
    _sheet(wb, "Price insights", ["capture_date", "route", "travel_date", "horizon", "lowest_price",
                                  "google_level", "typical_low", "typical_high"],
           ([r["capture_date"], A.NAME_OF.get(r["sector"], r["sector"]), r["target_date"], r["horizon"],
             r["lowest_price"], r["price_level"], r["typical_low"], r["typical_high"]] for r in ins))
    curves = A.booking_curves()
    leads = sorted({l for c in curves.values() for l, _v in c["points"]}, reverse=True)
    lookup = {g: dict(c["points"]) for g, c in curves.items()}
    _sheet(wb, "Booking curve", ["days_before_departure"] + [f"{g} (n={c['n']})" for g, c in curves.items()],
           ([l] + [_r(lookup[g].get(l)) for g in curves] for l in leads))
    prem = A.close_in_premium()
    _sheet(wb, "Close-in premium", ["route", "travel_date", "horizon", "median_change_vs_14d_%", "matched_flights"],
           ([A.NAME_OF[s], t, p["label"], _r(m), n] for s, p in prem.items() for t, m, n in p["by_date"]))

    wb.save(path)
    return path


def build_aviation_excel(path=AVIATION_XLSX):
    """Export civil-aviation metrics from aviation.db (long table + pivots)."""
    wb = Workbook()

    # Sheet 1: the dashboard view (month-to-date averages, stale repeats excluded)
    from render_dashboard import aviation_summary_rows
    wsd = wb.active
    wsd.title = "Dashboard"
    dcols = ["month", "section", "item", "avg"]
    _header(wsd, dcols)
    for r in aviation_summary_rows():
        wsd.append([r[c] for c in dcols])
    _autosize(wsd)

    # Sheet 2: full long/tidy history, with the stale-repeat flag
    ws = wb.create_sheet("Daily long")
    cols = ["capture_date", "report_date", "section", "item", "value_num", "value_raw", "unit", "source"]
    _header(ws, cols + ["stale_repeat"])
    rows = []
    if os.path.exists(AVIATION_DB):
        conn = sqlite3.connect(AVIATION_DB)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(f"SELECT {','.join(cols)} FROM aviation ORDER BY report_date, section, item").fetchall()
        except sqlite3.OperationalError:
            rows = []
        conn.close()
    stale = {(r["rd"], r["section"], r["item"]) for r in A.aviation_rows(include_repeats=True) if r["repeat"]}
    for r in rows:
        ws.append([r[c] for c in cols] + [1 if (r["report_date"], r["section"], r["item"]) in stale else 0])
    _autosize(ws)

    # Pivots: report_date (rows, oldest first) x column_key
    def pivot(sheet_name, predicate, col_key):
        ws2 = wb.create_sheet(sheet_name)
        dates, colnames, cell = [], [], {}
        for r in rows:
            if not predicate(r):
                continue
            dd, c = r["report_date"], col_key(r)
            if dd not in dates:
                dates.append(dd)
            if c not in colnames:
                colnames.append(c)
            cell[(dd, c)] = r["value_num"]
        dates.sort(key=lambda x: (A._report_dt(x) or 0))
        _header(ws2, ["report_date"] + colnames)
        for dd in dates:
            ws2.append([dd] + [cell.get((dd, c)) for c in colnames])
        _autosize(ws2)

    pivot("Load factor", lambda r: r["section"] == "Passenger Load Factor", lambda r: r["item"])
    pivot("On-time", lambda r: r["section"] == "On Time Performance", lambda r: r["item"])
    keep = {("Domestic traffic", "Departing flights"), ("Domestic traffic", "Departing Pax"),
            ("International traffic", "Departing flights"), ("International traffic", "Departing Pax")}
    scope = {"Domestic traffic": "Dom", "International traffic": "Int"}
    pivot("Traffic", lambda r: (r["section"], r["item"]) in keep, lambda r: f"{scope[r['section']]} {r['item']}")

    wb.save(path)
    return path


if __name__ == "__main__":
    print("Wrote", build_fares_excel())
    print("Wrote", build_aviation_excel())
