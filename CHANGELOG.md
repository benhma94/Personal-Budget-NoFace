# Changelog

## 0.1.25 — 2027-01-01

Version 0.1.24 → 0.1.25.

- Journal: a staged month-close adjustment can be removed with the Remove button beside "Staged" on Month close, even while other warnings block staging; posted entries are never touched
- Portfolio: the account breakdown chart's axis starts at $0
- Portfolio: units in the Holdings table show thousands separators and 2 decimals, for example 12,345.68
- Budget plan: clearing a saved cell leaves it blank in the workbook instead of putting back the old value

## 0.1.24 — 2026-12-29

Version 0.1.23 → 0.1.24.

- Portfolio: Refresh is faster; fund allocations come in a few batched requests and are kept for 7 days, and only the missing price days are downloaded
- Budget workbook is read once per change of the file, so Report, Budget and Journal open faster after a post
- One "as of" date in the top bar now sets the date for Report, Portfolio, Retirement and Taxes
- Report, Taxes, Retirement and Portfolio: click a figure to open the rows behind it
- Journal: entries are checked as you type them
- Journal: review with the keyboard (J and K to move, Enter to confirm, 1 to 9 to pick a category), select several rows at once, and follow the steps on a linked step bar
- Ctrl+K opens a command bar on any tab to jump to a tab, an account or a transaction search
- Actions that can't be undone, like deleting a row or posting to the workbook, now use hold to confirm instead of a pop-up; deleting a learned rule now asks too
- True zero amounts show as a dash on every tab
- Small motion touches: empty states settle in and finishing the review queue gets a short burst; all of it is off under reduced motion

## 0.1.23 — 2026-12-26

Version 0.1.22 → 0.1.23.

- Taxes: the tax year list now starts at your first year in the Portfolio export, so you can look back at earlier years; a year before 2025 uses the 2025 rules with that year's own TFSA and RRSP dollar limits
- Taxes: each account in Lifetime contributions opens to the dated contributions and withdrawals behind its totals
- Taxes: a taxable FHSA withdrawal now gives room back, first to cover any excess and then for later years, outside the $40,000 lifetime limit; qualifying withdrawals for a home don't
- Taxes: an FHSA excess left at the end of a year now uses up the next year's room first

## 0.1.22 — 2026-12-25

Version 0.1.21 → 0.1.22.

- Taxes: pick the tax year from a dropdown instead of the 2025, 2026 and 2027 buttons
- Taxes: a new Lifetime contributions panel shows how much you have put into and taken out of each RRSP, TFSA and FHSA in total, and the FHSA against its $40,000 lifetime limit
- Taxes: contributions and withdrawals now come from the Portfolio export only; the Ledger accounts section is gone from Edit room, and older room files still load
- Taxes: the FHSA opening year starts at the year of your first FHSA contribution, and you can still change it
- Updates: NOFACE tells you a newer version is available as soon as it finds one and shows the download's progress; Restart to update appears once the download is done
- NOFACE is now a desktop app: the phone-width layouts are gone, and narrow windows keep the desktop layout and scroll sideways
- finance-hub no longer takes `--host`; the hub only answers on 127.0.0.1

## 0.1.21 — 2026-12-25

Version 0.1.20 → 0.1.21.

- Taxes: a new tab, between Retirement and Journal, shows how much RRSP, TFSA and FHSA room you have used and have left for 2025, 2026 or 2027
- Taxes: enter the room CRA shows you once a year; contributions and withdrawals are counted from the Portfolio export and from Journal transfers into accounts you mark
- Taxes: RRSP contributions in the first 60 days of a year count for the year before, TFSA withdrawals come back the next January 1, and FHSA room carries forward up to $8,000
- Taxes: you are warned when a contribution goes over your room
- Taxes: this release carries the 2025 and 2026 limits and the announced 2027 limits (RRSP $35,390, TFSA $7,500)
- Example data: the example workbook now includes RRSP, TFSA and FHSA accounts

## 0.1.20 — 2026-12-24

Version 0.1.19 → 0.1.20.

- Portfolio: deposits, withdrawals, share splits and manual prices no longer create false jumps that inflated volatility
- Portfolio: dividends are no longer counted twice for holdings priced by Yahoo
- Portfolio: volatility now counts market days only and ignores implausible one-day moves
- Portfolio: the refresh log lists days that moved far from the benchmark, so you can check them for data errors
- Portfolio: returns and risk figures may differ from earlier versions; press Refresh to recalculate
- Retirement: Monte Carlo now treats the return you enter as a compound yearly return, so its median matches the Base case
- Retirement: the Monte Carlo zoom label shows whole years

## 0.1.19 — 2026-12-24

Version 0.1.18 → 0.1.19.

- Retirement: a new chart shows where each year's money comes from, by source
- Retirement: the Tax by year table is more compact and easier to read on narrow screens
- Retirement: tiny negative percentages now show as 0.0% instead of -0.0%

## 0.1.18 — 2026-12-23

Version 0.1.17 → 0.1.18.

- Clearer text throughout the app: shorter help notes and plainer wording
- Error messages read the same way everywhere, and most now say what to do next
- Counts read correctly in the singular and plural

## 0.1.17 — 2026-12-23

Version 0.1.16 → 0.1.17.

- New Settings panel (gear button, top right): see the version you're running and which folder your data loads from
- In the installed app, choose another data folder (type it or browse), then save and restart
- Security: NOFACE now refuses requests from other websites open in your browser

## 0.1.16 — 2026-12-22

Version 0.1.15 → 0.1.16.

- In-app updates: when a new version is downloaded, a banner offers "Restart to update" (or it installs when you close NOFACE)
- Every view shows the installed version and a "Check for updates" button
- While open, NOFACE checks for updates once a day

## 0.1.15 — 2026-12-22

Version 0.1.14 → 0.1.15.

- Speed up the ready-date search on the tax-aware model; fit scenarios on phones
- Return budget-impact odds before the slower ready-date search
- Add tax-aware Canadian retirement planning
- Link Budget edits to Retirement odds, with named scenarios
- Journal: local categorizer with confidence scores and a review queue

Drafted from commit messages by the publish workflow.

## 0.1.14 — 2026-12-12

Version 0.1.13 → 0.1.14.

- Tighten Portfolio, Retirement and Budget highlight cards

Drafted from commit messages by the publish workflow.

## 0.1.13 — 2026-12-12

Version 0.1.12 → 0.1.13.

- Tighten Report tab highlight cards
- docs: drop private design.md reference from DEVELOPMENT.md

Drafted from commit messages by the publish workflow.

## 0.1.12 — 2026-12-11

Version 0.1.11 → 0.1.12.

- feat: redesign the hub dashboard on one shared design system (colour, type and spacing tokens, shared panels, tables, buttons, tabs and states)
- feat: rebuild the Report, Budget, Portfolio, Retirement and Journal views on the new layout, with clearer loading, empty and error states
- feat: new top bar with text tabs and a refreshed flat NOFACE icon
- feat: bundle Chart.js and the IBM Plex fonts with the app, so the dashboard no longer needs a network connection to load them
- fix: improve keyboard access and screen reader labels (sortable column headings, tabs, drawers and toasts)
- fix: layout fixes for narrow and small screens

## 0.1.11 — 2026-12-03

Version 0.1.10 → 0.1.11.

- feat: add functionality to create new asset and liability accounts from the dashboard
- feat: enhance CSV import handling for layout changes and filename recognition
- feat: add handling for unmatched internal transfers in Wealthsimple CSV importer
- feat: implement manual price overrides for portfolio holdings
- fix: reduce artifact retention days from 30 to 1
- feat: cache provider misses so failed price lookups are not retried every refresh
- feat: batch LSEG data requests and improve currency handling
- fix: left-align account names in Report → Balance sheet for readability on narrow screens

Drafted from commit messages by the publish workflow.

## 0.1.10 — 2026-11-09

Version 0.1.9 → 0.1.10.

- fix: Reconcile "Where spending went" total with Spending card

Drafted from commit messages by the publish workflow.

## 0.1.9 — 2026-11-06

Version 0.1.8 → 0.1.9.

- feat: Convert account filters to themed combobox inputs in Journal and Budget tabs

Drafted from commit messages by the publish workflow.

## 0.1.8 — 2026-11-01

Version 0.1.7 → 0.1.8.

- feat: Implement combobox for account pickers in Journal and Budget tabs with styled dropdown

Drafted from commit messages by the publish workflow.

## 0.1.7 — 2026-10-31

Version 0.1.6 → 0.1.7.

- feat: Add portfolio transactions upload feature to Journal tab with preview and save functionality

Drafted from commit messages by the publish workflow.

## 0.1.6 — 2026-10-29

Version 0.1.5 → 0.1.6.

- feat: Implement type-to-filter account pickers in Journal and Budget tabs

Drafted from commit messages by the publish workflow.

## 0.1.5 — 2026-10-29

Version 0.1.4 → 0.1.5.

- feat: Implement manual journal entry feature with validation and batch recording
- chore: Update .gitignore to remove specific Calcifer backup entries
- chore: Remove project configuration file as part of cleanup
- feat: Enhance budget transaction editing with support for unposted journal rows and improved UI elements

Drafted from commit messages by the publish workflow.

## 0.1.4 — 2026-10-19

Version 0.1.3 → 0.1.4.

- feat: Add support for displaying amounts in cents and improve account selection in mapping form

Drafted from commit messages by the publish workflow.

## 0.1.3 — 2026-10-17

Version 0.1.2 → 0.1.3.

- feat: Update settings management to support legacy paths and enhance data environment handling

Drafted from commit messages by the publish workflow.

## 0.1.2 — 2026-10-17

Version 0.1.1 → 0.1.2.

- feat: Enhance folder selection and settings management for data directory

Drafted from commit messages by the publish workflow.

## 0.1.1 — 2026-10-11

Version 0.1.0 → 0.1.1.

- Implement code changes to enhance functionality and improve performance
- feat: Add developer guide and update README for improved onboarding

Drafted from commit messages by the publish workflow.

## 0.1.0 — 2026-10-10

First release with a Windows installer: 0.1.0.

- NOFACE now ships as a Windows installer. Download `NOFACE-win-x64-Setup.exe`
  from this release and run it; no Python, uv, or setup script is needed.
- The installed app keeps its workbooks, journal database, and logs in
  `Documents\NOFACE`. On first run it copies the example workbooks there so every
  tab opens immediately. Set the `NOFACE_HOME` environment variable to use another
  folder.
- The installed app checks this repository for new releases when it starts,
  downloads them in the background, and installs them after NOFACE closes.
- Running from source with `setup.ps1` and `NoFace.lnk` works as before.
