# How the runs happen

Two GitHub Actions workflows, both commit their results back to `main`, and GitHub Pages
republishes the dashboard after each commit.

| Workflow | Trigger | Does | SerpAPI credits |
|---|---|---|---|
| **Daily fare capture** (`capture.yml`) | Your button: Actions → Daily fare capture → Run workflow | Fares + insights, aviation, dashboard, Excel | 7 fixed + rotation from the month's surplus; never past 250 (0 if already captured today) |
| **Aviation capture** (`aviation.yml`) | Automatic 5×/day (07:50, 10:50, 13:50, 16:50, 19:50 IST) + its own button | Aviation, dashboard, aviation Excel; commits only when a new report day arrives | none |

Why the split: fares cost credits, so they stay on your button. Aviation is free and the
government page shows only the previous day, so it is scheduled several times a day — if
GitHub skips a slot, the next one still catches the day. The dashboard's health strip shows
"days with aviation data, last 30" so you can see whether the schedule is keeping up.

If both jobs push at the same moment, the second one rebuilds on top of the first
(fares are only written by the fare job, so nothing is lost).

## One-time setup (already done)
- Secret `SERPAPI_KEY` in Settings → Secrets and variables → Actions.
- Settings → Actions → General → Workflow permissions → Read and write.
- Settings → Pages → Deploy from branch `main`, folder `/`.

Pushing changes to files under `.github/workflows/` needs a token with the **workflow**
scope as well as **repo**.

## Run locally
```bash
cd ~/Desktop/MMT && python3 capture.py
```
