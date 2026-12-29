# NOFACE — Developer guide

This guide covers running NOFACE from source, developing it, and the technical
details behind each tab. Most people should install NOFACE from the
[latest release](https://github.com/benhma94/Personal-Budget-NoFace/releases/latest)
instead; see the main [README](../README.md).

The installed app keeps its data in `Documents\NOFACE\data` and its logs in
`Documents\NOFACE\logs`. To read the workbooks from another folder, launch it with
Shift held (or run `NOFACE.exe --choose-folder`) and pick the folder that holds
`Personal Budget.xlsx`, for example a source checkout's `app\data`. The choice is
saved per PC in `%LOCALAPPDATA%\NOFACE Settings\settings.json` (outside the
install folder `%LOCALAPPDATA%\NOFACE`, which reinstalling wipes; a choice saved
by 0.1.2 in `%LOCALAPPDATA%\NoFace` is still read), and NOFACE offers the
picker again if that folder has no workbook. The user environment variable
`NOFACE_HOME` still overrides both: it names a folder that contains (or will
contain) `data\`.

## Folder layout

The repo root holds only `NoFace.lnk` (plus the README and the license).
Everything else lives in `app\`: the code (`src\`, `tests\`, `scripts\`),
setup scripts, the runtime, logs, and your private data in `app\data\`.
Unless stated otherwise, paths and commands below are relative to `app\`.

## Run from source (5 minutes)

**Requirements:** Windows 10 or later and [uv](https://docs.astral.sh/uv/getting-started/installation/)
(`powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`).
LSEG Workspace is optional and only needed for live portfolio prices.

```powershell
git clone https://github.com/benhma94/Personal-Budget-NoFace.git
cd Personal-Budget-NoFace\app
Copy-Item 'examples/Personal Budget Template.xlsx' 'data/Personal Budget.xlsx'
Copy-Item 'examples/Portfolio Template.xlsx' 'data/portfolio.xlsx'
powershell -ExecutionPolicy Bypass -File setup.ps1
```

`setup.ps1` builds the runtime, then creates `NoFace.lnk` in the repo
root (add `-Desktop` to also put a copy on the desktop). Double-click
**`NoFace.lnk`**; it opens `http://127.0.0.1:8765`.

The Budget, Report, Journal, and Retirement tabs work right away with the
synthetic example data. The Portfolio tab shows data only after its first
**Refresh** (see [Optional: live portfolio data](#optional-live-portfolio-data)).

## Personal finance hub

`NoFace.lnk` (created by `setup.ps1`) is the single entry point. The Budget, Report, and Journal tabs use
your workbook. The Portfolio tab renders the last cached pipeline run (fast, and
works even with LSEG Workspace closed) and has its own **Refresh** button that
reruns the pipeline described below in the background. Press it after opening
LSEG Workspace when you want current prices.

The Portfolio tab shows positions, geographic/sector/asset-class exposure,
annualized time-weighted return vs an allocation-matched blended benchmark, and
a full risk suite (StDev, VaR 95/99%, Sharpe, Beta, Correlation, Information
Ratio, Treynor, Jensen's Alpha). Base currency: CAD.

Budget-to-Retirement link (`finance_hub/budget_link.py`): unsaved Budget-grid
edits become signed annual deltas per category, measured against each cell's
saved value or, if blank, its suggestion. Their sum changes
`annual_contribution`; the expense part also changes `annual_spending` and
every `spending_phases[].annual_amount` unless "carry into retirement" is off.
All other retirement inputs (including the tax-aware `tax` object) pass through
untouched. `POST /api/budget-link/impact` returns success odds and the earliest
retirement date meeting a target (default 90%), found by bisecting months with
`forecast_retirement`. Named scenarios live in `budget_scenarios.json` beside the
portfolio payload (`--scenarios` overrides) via `GET/POST /api/scenarios`,
`DELETE /api/scenarios/<name>` and `POST /api/scenarios/compare`.

The Retirement tab combines annualized year-to-date spending from the Budget
workbook with the cached current Portfolio value. It projects conservative,
base, and optimistic fixed-return paths in today's CAD, with editable growth,
inflation, retirement-income, and effective withdrawal-tax assumptions. These
inputs are remembered in the browser until **Reset to live data** is pressed.
Expected nominal growth defaults to 5%, a long-run planning assumption. The
money-weighted since-inception return from the Portfolio tab is shown beside it
for reference only.
An informational source tile shows the current TFSA value plus the cost base
of the non-registered account, both as a dollar total and as a share of the
portfolio. It does not change the forecast's effective tax-rate input.
The retirement start date can be delayed. Before that date, the portfolio is
projected to grow without withdrawals or additional contributions; the
60-year runway and spending withdrawals begin on the selected retirement date.
The projection is illustrative and does not model market sequence risk or
account-specific tax and withdrawal rules.

The Taxes tab (`finance_hub/tax_year_api.py`, engine in `tax_year.py`) shows
RRSP, TFSA and FHSA room for a tax year. `GET /api/tax-year/payload?year=`
returns the shape in `docs/contracts/tax-year-payload.md`; `POST
/api/tax-year/inputs` saves the room you enter to `tax_year.json` beside the
portfolio payload, never in a workbook. Contributions come only from the
`activities-export-*.csv` files beside the Portfolio workbook (the Portfolio
view's registered accounts). The FHSA opening year defaults to the year of
the first FHSA contribution there until you enter one.

Every limit comes from the tax-parameter files in
`src/finance_hub/tax_parameters/ca/` (schema: `docs/contracts/tax-parameters.md`),
a copy of `data/tax-parameters/ca/` in the website repo (benhma94.github.io).
Update the rules each year:

1. November, when CRA posts next year's limits: add `<next year>.json` with
   `"status": "announced"` in the website repo, add the year to `index.json`,
   and extend `history.json`. Every value names its source.
2. January: change that file's status to `"final"` once CRA's figures are out.
3. Copy the files into NoFace and check them:
   `uv run --frozen python scripts/sync_tax_params.py --site <path to benhma94.github.io>`
   (`--check` only reports whether the copy is current), then run the tests.
4. Name the rules year in the release notes.

A year with no file falls back to the nearest year, and the tab says so.

For development, or to launch without `NoFace.lnk`, `uv run --frozen finance-hub` still works:

```powershell
$env:UV_PROJECT_ENVIRONMENT = "C:\venvs\personal-budget"
uv run --frozen finance-hub
uv run --frozen finance-hub --workbook "data/Personal Budget.xlsx" --portfolio-workbook data/portfolio.xlsx --port 8765
```

### Hub front end

The hub's look is one design system.
Colour, type, spacing and motion tokens live only in
`src/finance_hub/assets/tokens.css`; `theme.css` holds the global rules and the
shared `nf-*` components, and each view's stylesheet is scoped under its own
`.view-*` class. Charts take their colours from `chart-theme.js`
(`NFChart.color(role)` and `NFChart.categorical(i)`), so no view CSS or JS holds a
hex, `rgb()` or `oklch()` value.

The hub works offline: Chart.js 4.4.1 (`chart.umd.min.js`) and IBM Plex Sans
400/500/600 and Plex Mono 400 (`*.woff2`, licence in `OFL.txt`) are vendored in
`assets/` and served by `server.py`. When adding an asset file, list it in
`server.py`'s `_ASSETS`.

## Development setup

```powershell
uv python install
$env:UV_PROJECT_ENVIRONMENT = "C:\venvs\personal-budget"
uv sync --extra dev
```

The project pins Python in `.python-version` and requires a uv-managed interpreter. Its virtual environment is kept on local disk in `C:\venvs\personal-budget` instead of the project folder, so every computer gets its own machine-local environment. `NoFace.lnk` does not use this environment (it runs the runtime built by `setup.ps1`). When running `uv` manually in a new PowerShell session, set the variable as shown above first. Run commands through `uv run`; activating the environment is optional.

### Setup and multiple computers

Run `powershell -ExecutionPolicy Bypass -File app\setup.ps1` once on each PC, then
double-click `NoFace.lnk`. Switches: `-Desktop` (also copy the shortcut to the
desktop) and `-Force` (rebuild the runtime even if it looks current).

The shortcut, Windows executable, and installer use `src\finance_hub\assets\noface.ico`,
a multi-size Windows export (16, 32, 48 and 256 px) of the flat N mark in `shell.html`
(one solid `--color-brand` tile, no gradient). When changing the SVG branding, update
this icon too. Setup refreshes a local copy in
`%LOCALAPPDATA%\NOFACE Runtime\noface.ico` on every run; rerun with `-Desktop` to refresh
an existing desktop shortcut's icon.

- **Runtime.** The first run builds the runtime once, in `app\.runtime\` inside the
  project folder (so on the share). Only that build needs `uv`. Each PC then
  mirrors it to `%LOCALAPPDATA%\NOFACE Runtime` so startup is fast and doesn't
  load packages over the network. (Not `%LOCALAPPDATA%\NoFace`: that is the
  installed app's folder, which its updates wipe.) `app\.runtime\` and `NoFace.lnk` are machine-built
  and git-ignored.
- **Dependency changes.** When `uv.lock` changes, rerun `setup.ps1` on one PC to
  rebuild the shared runtime, then once on each other PC. The launcher shows a
  prompt to rerun it when a PC's mirror is out of date.
- **Security warnings.** Dotted-IP network paths are in the Internet zone, which
  triggers warnings on launch. `setup.ps1` adds the host to the current user's
  Local Intranet zone (a registry entry, no admin needed), which removes them.
  Alternatively, map the drive through a hostname such as a Tailscale MagicDNS
  short name.
- **One PC at a time.** A lock file, `app\data\.noface.lock`, stops NOFACE from
  running on two PCs at once; the second launch shows a message naming the PC
  that has it open. A lock not refreshed for 2 minutes is treated as stale. Also
  close `Personal Budget.xlsx` in Excel on the other computer. The SQLite files
  in `data/` are not safe for simultaneous writers over SMB.
- **Logs.** Output goes to `app\logs\finance-hub.log`.
- If you use live portfolio data, run `setup_lseg_app_key.bat`. The key is
  stored per Windows user.
- If git reports "dubious ownership", add the share path to that user's
  `safe.directory`.

## Local account profile

The quick start copies the synthetic workbook into the ignored data folder:

```powershell
Copy-Item 'examples/Personal Budget Template.xlsx' 'data/Personal Budget.xlsx'
```

The template has five clearly labeled example Journal entries, one month of
budget targets, and zero opening balances. Replace the examples with your own
entries before using the figures. Keep Journal dates as dates and amounts as
positive numbers; use the Debit and Credit columns to indicate direction.
Budget income targets are positive and expense targets are negative. Add
month-end dates in Budget row 13 and keep category labels in rows 16–47.
The Report tab needs at least one dated Journal entry. The Portfolio tab uses
a separate `data/portfolio.xlsx` workbook.

Copy `src/budget_dashboard/profile.example.json` to `data/profile.json`, then
replace the example categories, account names, aliases, and month-close
accounts with the exact labels in your workbook. The local profile is ignored
by Git. Report, Budget, Journal, and month close use the same profile, so an
account classified as an asset or liability keeps that classification across
the app. The two month-close accounts must be listed under `asset_accounts`.
The example workbook already matches the synthetic profile; when you rename
an account or category, update both the workbook and profile. New asset and
liability accounts can be added from the Journal tab's **Accounts** sub-tab,
which updates both.
Set `FINANCE_PROFILE_PATH` to an alternative JSON path if you run the app from
outside the project folder. If no local profile exists, the synthetic example
profile is used; customize it before relying on reports from a real workbook.

Keep the workbook, transaction exports, market-data caches, and merchant seed
rules under `data/`. Those files, other workbook exports, and backups are
ignored by Git. Review `git status` before every commit.

## Optional: live portfolio data

The Portfolio tab needs LSEG Workspace for market data, an LSEG app key, and a
Wealthsimple activities export for your transactions. LSEG Workspace is the
primary source for prices, FX, metadata, and Lipper fund data. Yahoo Finance is
used only as a per-instrument fallback.

Run `setup_lseg_app_key.bat` and enter the key in its masked prompt. The helper
stores `LSEG_APP_KEY` in the Windows user environment without putting the value
in this repository, shell history, or console output. The launcher loads the
persisted value directly, so it works immediately without signing out.

Keep LSEG Workspace running while generating reports. The app key is read from
the environment and is never written to the workbook or cache.

Upload a Wealthsimple activities export in the hub under **Journal → Import →
Portfolio transactions**. It shows the row count, date range, activity types,
and any skipped rows, then saves the file as
`data/activities-export-YYYY-MM-DD.csv` (today's date; a same-day upload
replaces the earlier one). The file is not added to the journal. You can also
copy the export into `data/` by hand under that name. The tool auto-detects the
most recent file in `data/`, or accepts an explicit path through
`--transactions-csv`.

Copy `src/portfolio_tracker/symbols.example.json` to `data/symbols.json` to
configure ticker exceptions for your transactions: bare U.S. listings,
provider-to-price-source aliases, and instruments priced through the workbook's
PriceOverrides sheet. `PORTFOLIO_SYMBOLS_PATH` selects an alternative JSON file.
The local JSON file is ignored by Git.

Then press **Refresh** on the Portfolio tab (see [Run](#run)).

## Configure the workbook

Open `data/portfolio.xlsx` and maintain the **Config**, **PriceOverrides**, and
**InstrumentMap** sheets. Config includes the base currency, risk-free rate,
inception date, classification cache TTL, and benchmark blend. InstrumentMap
maps canonical tickers to LSEG RICs and Yahoo fallback symbols.

PriceOverrides holds manual CAD prices for holdings no provider can price. A
price applies from its `updated` date (the report date if blank); earlier days
are interpolated from your own trade prices. They never update on their own; edit them from **Holdings → Manual prices** on the
Portfolio tab (which also stamps an `updated` date), then press Refresh.

The benchmark uses direct LSEG indices: `.TRGSPTSE` (S&P/TSX Composite Total
Return) for Canadian equity, `.SPXTR` (S&P 500 Total Return)
for U.S. equity, `.FTDLMSXNA` (FTSE Developed All Cap ex North America) for
other international equity, and `.FT26045CADT` (FTSE Canada Universe Bond
Total Return Index, CAD) for debt. Legacy `.GSPTSE`, `XIC.TO`, `^GSPC`,
`XAW.TO`, and `XBB.TO` Config entries are automatically translated to these
LSEG RICs. If direct index history is unavailable, the Canadian sleeve falls
back to adjusted `XIC.TO` prices and the debt sleeve falls back to `XBB.TO`.
On each report run, component weights are matched to the portfolio's current
look-through allocation. Cash, other or unknown asset classes, unknown equity
geography, and unidentifiable holdings are excluded from the denominator before
the weights are normalized to 100%. This is a current-allocation benchmark, not
a perfect historical-allocation benchmark: weights reflect the current
identifiable allocation and are rebalanced daily.

The configured inception date is a lower-bound preference. If it predates the
first imported transaction, reporting begins on the first transaction date.

## Run

Press **Refresh** on the Portfolio tab of the hub (see "Personal finance hub"
above) with LSEG Workspace open. That runs the same pipeline described below
in the background, streams its console output into the tab, and re-renders
the dashboard when it finishes — the Excel reports and the cached dashboard
payload are both updated in place.

For scripting, or to run the pipeline without the hub, `portfolio-tracker` is
still a standalone console script that validates `uv` is available, runs the
processing pipeline, updates the Excel reports, and writes the cached
dashboard payload:

```powershell
uv run --frozen portfolio-tracker
uv run --frozen portfolio-tracker --refresh-lseg
uv run --frozen portfolio-tracker --as-of 2026-08-25
```

The default run uses cached market data where valid. Pass `--refresh-lseg`
only when you want to force fresh Lipper allocation snapshots. A RIC that LSEG
can't serve (e.g. an unmapped US stock) is remembered in `cache.sqlite` for 7
days and goes straight to Yahoo; adding an `InstrumentMap` row with a new RIC
retries LSEG immediately. LSEG prices, metadata and Lipper allocations are
requested in batches of 50 RICs. Lipper allocation snapshots are reused for
`cache_ttl_classifications_days` (Config sheet, 7 by default), since funds report
them monthly at most. A price's currency always comes from the provider that supplied the
price, and a holding whose currency has no FX rate is reported as unpriceable
instead of failing the run. The run log prints how long each stage took.

Each run merges every `data/activities-export-*.csv` (oldest first; an
activity already in an earlier file is skipped), so an import can be a short
recent export rather than the full history. Same-day imports are saved as
`activities-export-YYYY-MM-DD-2.csv` and so on, never overwritten. If
Wealthsimple later corrects or removes an activity, the old copy stays in the
older files: re-export the full history and delete the older files. The run then updates these five
`Report_*` sheets in `data/portfolio.xlsx`, and caches the dashboard payload to
`data/portfolio_payload.json` (read by the hub's Portfolio tab):

- `Report_Positions` — current holdings, last price, FX, CAD value, weight
- `Report_Exposure` — geographic / sector / asset-class breakdown with ETF lookthrough
- `Report_Performance` — TWR (YTD, 1Y, 3Y, 5Y, since-inception) vs an allocation-matched blended benchmark; horizons of one year or longer are annualized
- `Report_Risk` — annualized risk suite vs benchmark
- `Report_Meta` — run timestamp, data through date, warnings

User-maintained sheets are never modified.

The Portfolio tab includes an interactive time-weighted-return window. Choose
custom start and end dates, or use the YTD/1Y/3Y/5Y/since-inception shortcuts,
to compare annualized portfolio and benchmark TWR, with cumulative TWR shown on
the chart. Contributions and withdrawals, including cash and in-kind security
transfers, are identified and removed from portfolio return; same-day movements
between tracked accounts net to zero. The portfolio
value chart follows the same selected window. The holdings table can be
filtered by Wealthsimple account type, and the account breakdown includes each
account's own security units and transaction-derived cash balance.

The tab also includes the full YTD/1Y/3Y/5Y/since-inception performance
table and detailed TWR-based risk statistics: volatility, VaR at 95%
and 99%, probability of loss, Sharpe, beta, correlation, information ratio,
Treynor ratio, and Jensen's alpha.

## Tests

```powershell
$env:UV_PROJECT_ENVIRONMENT = "C:\venvs\personal-budget"
uv run --frozen pytest
```

Tests use a `FakeDataSource` fixture — no network access required.

## Benchmark

`scripts/bench.py` times the hub's slow paths on a synthetic copy of the example
budget workbook (never your real data) and a stand-in price provider (no network):

```powershell
uv run python scripts/bench.py                 # 5,000 Journal rows, median of 3 runs
uv run python scripts/bench.py --rows 20000 --json
```

It reports seconds and full workbook parses per step, and how many days of price
history a refresh asks the provider for when the cache is a few days old.

## Return methodology

Performance reports use **time-weighted return**. Contributions and withdrawals
are removed from daily returns, so portfolio performance is not distorted by
the size or timing of external cash flows. YTD is reported cumulatively; 1Y, 3Y,
5Y, and since-inception results are annualized using their actual calendar-day
length. Risk statistics such as volatility, Sharpe ratio, and beta use the same
daily TWR series with 252-trading-day risk annualization.

Contributions count from the start of the day and withdrawals at the end of it.
Units held before a stock split are restated in post-split units for valuation,
because provider price history is split-adjusted. The refresh log lists days
where the portfolio moved more than 5 percentage points away from the benchmark;
check those for data errors, since a few such days can dominate volatility.

Holdings are valued at closes adjusted for splits but not dividends, because
dividends are already counted as cash. Benchmark components priced by Yahoo use
dividend-adjusted closes instead, since the benchmark holds no dividend cash.

## Budget planning

Open **Budget** to edit one year of the workbook's Budget sheet. Income and
expense categories each have twelve monthly cells; amounts retain the sheet's
sign convention (positive income, negative expenses). Unsaved cells show
dimmed suggestions based on prior budgets and recent actual-versus-budget
differences. Hover over a cell for its prior-year budget and actual.

Type values or choose **Fill blanks with suggestions**, then **Save changes**.
Filling suggestions preserves values you already typed. Changes remain local
until saved; switching years or tabs asks before discarding them. Emptying an
input cancels its staged edit rather than deleting a saved workbook value.
Saving creates a timestamped backup beside the workbook in `backups/`, verifies
the written values, and extends month columns when needed. Close the workbook
in Excel before saving. Return to **Report** to see the updated budget totals.

## Personal budget dashboard

Place `Personal Budget.xlsx` in `data/`, then open the Report tab of the hub
(`NoFace.lnk`). It reads the workbook live on every visit; it never saves or
changes the Excel file. The dashboard uses the Journal, Budget, and Ledger sheets and
includes selectable month, YTD, year-over-year, and custom month-range views,
budget variance, cash-flow and net-worth trends, category detail, and balances.
The YoY view can compare either the selected month or year-to-date totals with
the equivalent period in the prior year.

`budget-dashboard` remains available as a standalone console script — useful
for scripting or debugging the payload the hub serves — and writes that same
payload as JSON instead of opening a browser:

```powershell
$env:UV_PROJECT_ENVIRONMENT = "C:\venvs\personal-budget"
uv run --frozen budget-dashboard
uv run --frozen budget-dashboard --workbook "data/Personal Budget.xlsx" --output budget_dashboard.json
```

## Journal entry (CSV import)

Open the Journal tab of the hub (`NoFace.lnk`) for entering transactions instead
of typing them into Excel by hand. It never requires opening the workbook in
Excel; close it there first if it's open.

- **Import** — drop a bank CSV in. The first time a bank's column layout is
  seen, you map its Date/Description/Amount (or separate money-out/money-in)
  columns and pick which account it belongs to; that mapping is remembered by
  the file's header row and reused automatically afterward. If the bank later
  adds columns, the saved layout is still reused when its mapped columns are
  present and the filename family (name minus dates, e.g.
  `credit-card-activities`) or most headers match; ambiguous cases fall back to
  the mapping form. Already-imported
  rows (matched by account + date + amount + description) are skipped and
  reported, so re-uploading an overlapping statement is safe. A separate
  **Portfolio transactions** box on the same sub-tab takes the Wealthsimple
  activities export for the Portfolio tab (see
  [Optional: live portfolio data](#optional-live-portfolio-data)).
- **Review** — a sortable, filterable list of imported transactions. Rows
  matching a learned rule arrive pre-filled with a suggested category, marked
  "Suggested" until you confirm or edit them. Confirming a category reinforces
  or creates a rule, so later imports need less manual work over time.
  Review also works from the keyboard: J and K move through the rows, Enter
  confirms the active row's guess, and 1 to 9 pick from its ranked categories
  (`POST /api/transactions/candidates`: the guess first, then the merchant's
  other past categories, a matching rule, the word model's next best and the
  categories used most). Esc stops. None of these keys fire while you type in
  a field. A legend under the review queue lists them.
- **Ctrl+K** (any tab) opens a command bar: type to jump to a tab or a Journal
  step, open one account's transactions, or search transactions by text.
- **Transfers** — matching amounts with opposite signs across two of your own
  accounts (e.g. a credit-card payment) are suggested as a single transfer;
  confirming posts one line instead of two, avoiding double-counting.
- **Close** — choose a month to reconcile the investment and transit accounts
  named in your local profile at calendar month-end. The investment target is
  prefilled from the cached Portfolio total (with its as-of date shown and an
  editable override); enter the remaining transit balance manually. The assistant
  includes categorized transactions and confirmed transfers waiting in the
  Post queue, then previews optional `Investment Income` and `Transit`
  adjustments. Resolve every unconfirmed Review row first. Staged adjustments
  flow into the normal Post preview and must be posted on that month-end date.
- **Post** — pick one posting date, preview the aggregated Journal lines
  (grouped by account/category, same as manual entries), and post. Posting
  backs up the workbook first, edits only the Journal sheet's XML directly —
  never a full Excel load/save — and verifies every appended row reads back
  correctly afterward, restoring the backup automatically if anything looks
  wrong. Charts, tables, comments, and the Debit/Credit dropdowns are
  untouched. The **Manual entry** panel at the top of the Post tab is for
  lines that don't come from a CSV (cash, payroll splits, accruals): each
  line has its own date, Debit, Credit, amount, and note, and is written
  immediately through the same backup-and-verify path. It is recorded as a
  batch, so it appears under Recent batches, where it can be edited or deleted.
- **Rules** — view, add, and delete the learned merchant → category rules.
- **Accounts** — lists every Ledger account and category with its type, and
  adds a new asset or liability account (name, type, opening balance). Adding
  one appends a row to the Ledger sheet through the same backup-and-verify
  path as posting, then adds the name to `asset_accounts` or
  `liability_accounts` in your local profile (creating `data/profile.json` if
  needed). The account is usable at once, with no restart. Income and expense
  categories still have to be added by hand (Ledger, Budget rows, and profile).

An optional `data/merchant_seed_rules.json` can initialize rules in a new
Journal database. It contains a JSON list of `[pattern, category, note]`
entries and stays local with the other private data. Without it, a new
database starts with no merchant rules and learns them through Review.

The Journal tab is served by the same `finance-hub` process as the Budget and
Portfolio tabs — see "Personal finance hub" above for the launch commands.
Posting a batch immediately invalidates the Report tab's cache, so switching
back to Report shows the newly posted lines without a restart.

Imported transactions, learned rules, and remembered CSV layouts are stored
locally in `data/journal_entry.sqlite` (gitignored). Each post keeps a
timestamped backup of the workbook in `data/backups/`.
