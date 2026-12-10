"""
Configuration for the flight-fare tracker.

Edit this file to change which routes and booking horizon are tracked.
One SerpAPI Google Flights call returns EVERY flight for a route+date, so the
number of API calls per run is  daily routes x HORIZONS + CLOSE_IN + rotation slots.
Currently 6 daily routes + 1 close-in = 7 fixed calls per press; the rest of the
free 250 a month is spread over the international rotation routes.
"""

# --- Routes to search --------------------------------------------------------
# scope:     "domestic" or "international"
# max_stops: 0 = nonstop only; 1 = also keep one-stop itineraries (e.g. London)
# every:     "daily"  = searched on every press
#            "rotate" = shares the spare monthly budget; each press searches the
#                       rotation routes captured longest ago (see capture.py)
SECTORS = [
    {"sector": "DEL-BOM", "origin": "DEL", "destination": "BOM", "name": "Delhi → Mumbai",       "scope": "domestic",      "max_stops": 0, "every": "daily"},
    {"sector": "BLR-BOM", "origin": "BLR", "destination": "BOM", "name": "Bengaluru → Mumbai",   "scope": "domestic",      "max_stops": 0, "every": "daily"},
    {"sector": "DEL-HYD", "origin": "DEL", "destination": "HYD", "name": "Delhi → Hyderabad",     "scope": "domestic",      "max_stops": 0, "every": "daily"},
    {"sector": "DEL-GOI", "origin": "DEL", "destination": "GOI", "name": "Delhi → Goa",           "scope": "domestic",      "max_stops": 0, "every": "daily"},
    {"sector": "BOM-MAA", "origin": "BOM", "destination": "MAA", "name": "Mumbai → Chennai",      "scope": "domestic",      "max_stops": 0, "every": "daily"},
    {"sector": "DEL-DXB", "origin": "DEL", "destination": "DXB", "name": "Delhi → Dubai",         "scope": "international", "max_stops": 0, "every": "daily"},
    {"sector": "BOM-SIN", "origin": "BOM", "destination": "SIN", "name": "Mumbai → Singapore",    "scope": "international", "max_stops": 0, "every": "rotate"},
    {"sector": "DEL-LHR", "origin": "DEL", "destination": "LHR", "name": "Delhi → London",        "scope": "international", "max_stops": 1, "every": "rotate"},
    {"sector": "BOM-DXB", "origin": "BOM", "destination": "DXB", "name": "Mumbai → Dubai",        "scope": "international", "max_stops": 0, "every": "rotate"},
    {"sector": "BOM-AUH", "origin": "BOM", "destination": "AUH", "name": "Mumbai → Abu Dhabi",    "scope": "international", "max_stops": 0, "every": "rotate"},
    {"sector": "DEL-BKK", "origin": "DEL", "destination": "BKK", "name": "Delhi → Bangkok",       "scope": "international", "max_stops": 0, "every": "rotate"},
    {"sector": "HYD-DXB", "origin": "HYD", "destination": "DXB", "name": "Hyderabad → Dubai",     "scope": "international", "max_stops": 0, "every": "rotate"},
    {"sector": "BOM-JED", "origin": "BOM", "destination": "JED", "name": "Mumbai → Jeddah",       "scope": "international", "max_stops": 0, "every": "rotate"},
]

# --- SerpAPI budget -------------------------------------------------------------
# Free plan: 250 searches a month. Each press reads the remaining count from
# SerpAPI's account endpoint (free) and spends only the surplus over what the
# daily searches still need this month on rotation routes. A small reserve is
# kept for manual tests.
MONTHLY_SEARCH_BUDGET = 250
BUDGET_RESERVE = 5

# --- Booking horizon: label -> number of days ahead of the capture date -------
HORIZONS = [
    ("+2wk", 14),
]

# The horizon behind the fare index, route tables and period comparisons.
MAIN_HORIZON = "+2wk"

# --- Close-in searches (booking curve) ---------------------------------------
# One extra search per entry per run, a few days before departure, so the same
# travel date is priced both 14 days out and close in (sector, label, days).
CLOSE_IN = [
    ("DEL-BOM", "+3d", 3),
]

# --- Dashboard display -------------------------------------------------------
# Every flight is STORED (full history -> Excel). The dashboard shows at most
# this many flights per airline per route (spread across the day), so it stays
# readable. The yield tiles are still computed over ALL captured flights.
MAX_PER_AIRLINE_DISPLAY = 5

# Airlines that get their own yield / load-factor tiles at the top.
FEATURED_AIRLINES = ["IndiGo", "Air India"]

# --- Search parameters -------------------------------------------------------
CURRENCY = "INR"
COUNTRY = "in"     # gl
LANGUAGE = "en"    # hl

# --- Files -------------------------------------------------------------------
DB_PATH = "prices.db"
DASHBOARD_PATH = "dashboard.html"
