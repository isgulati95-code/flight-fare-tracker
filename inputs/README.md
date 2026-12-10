# Inputs for the private IndiGo nowcast

Public figures that cannot be fetched by script, kept here so a monthly Claude scheduled task can
update them and the private dashboard (on the owner's Mac) can pull them.

- `atf_monthly.csv` — IOCL ATF price for domestic airlines, Delhi, ₹ per kilolitre, one row per
  month (revised on the 1st). `status` = official once confirmed; `note` names the source and date.
- `reported_quarters.csv` — IndiGo's reported quarters from the earnings presentation and results
  release. Money in ₹ million; `plf` as a fraction; `cask_ex_fuel_fx` is the deck's "CASK ex fuel
  ex forex" (₹, net of finance income).

- `schedules.csv` — DGCA-approved seasonal schedules (summer late Mar–late Oct, winter late Oct–late
  Mar): weekly departures in total and per airline, plus later cuts as notes.

Nothing in the tracker itself reads these files.
