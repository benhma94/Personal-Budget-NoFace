"""Tests for the finance-hub static asset bundle: the shell HTML plus the
per-view CSS/JS that used to live in three separate Python HTML-template
modules — budget_dashboard/html.py, portfolio_tracker/io_html.py, and
journal_entry/html.py — all deleted now that the hub serves one page with
six tabs (Report, Budget, Portfolio, Retirement, Taxes, Journal) instead of
three standalone dashboards.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

_ASSETS = Path(__file__).parent.parent / "src" / "finance_hub" / "assets"
_VIEW_PREFIXES = {
    "budget": ".view-budget",
    "budget-plan": ".view-budget-plan",
    "portfolio": ".view-portfolio",
    "retirement": ".view-retirement",
    "tax-year": ".view-tax-year",
    "journal": ".view-journal",
}
_NAV_ORDER = ["budget", "budget-plan", "portfolio", "retirement", "tax-year", "journal"]


def _read(name: str) -> str:
    return (_ASSETS / name).read_text(encoding="utf-8")


def test_every_declared_asset_file_exists():
    for name in (
        "chart-theme.js", "shell.html", "theme.css", "tokens.css", "base.css", "hub.js", "settings.js", "combobox.js",
        "command-bar.js", "as-of.js", "drill-drawer.js", "motion.js", "hold-confirm.js",
        "budget.css", "budget.js",
        "budget-plan.css", "budget-plan.js",
        "portfolio.css", "portfolio.js",
        "retirement.css", "retirement.js", "scenarios.js",
        "tax-year.css", "tax-year.js",
        "journal.css", "journal.js",
        "chart.umd.min.js", "OFL.txt",
        "plex-sans-400.woff2", "plex-sans-500.woff2", "plex-sans-600.woff2",
        "plex-mono-400.woff2",
    ):
        assert (_ASSETS / name).is_file(), name


def test_server_serves_every_asset_the_shell_loads():
    """A script or stylesheet the shell names but the server doesn't list is a 404."""
    shell = _read("shell.html")
    css = "\n".join(path.read_text(encoding="utf-8") for path in _ASSETS.glob("*.css"))
    names = set(re.findall(r"/assets/([\w.-]+)", shell + css))
    assert names, "no assets found in the shell"
    from finance_hub import server

    assert names - server._ASSETS == set()


def test_vendored_fonts_are_woff2():
    for name in ("plex-sans-400", "plex-sans-500", "plex-sans-600", "plex-mono-400"):
        assert (_ASSETS / f"{name}.woff2").read_bytes()[:4] == b"wOF2", name


def test_shell_loads_nothing_from_the_network():
    """The hub is an offline desktop app: no remote scripts or stylesheets."""
    shell = _read("shell.html")
    assert not re.search(r"""(?:src|href)=["']?(?:https?:)?//""", shell)


def test_shell_wires_up_the_six_top_level_views():
    shell = _read("shell.html")
    for view in _NAV_ORDER:
        assert f'data-view="{view}"' in shell
        assert f'id="view-{view}"' in shell
    assert re.search(r'<section id="view-tax-year" class="hub-view view-tax-year">', shell)
    assert '<button data-view="tax-year">Taxes</button>' in shell


def test_top_level_nav_uses_the_expected_order():
    shell = _read("shell.html")
    nav = re.search(r'<nav class="hub-nav"[^>]*>(.*?)</nav>', shell, re.DOTALL).group(1)
    order = re.findall(r'data-view="([\w-]+)"', nav)
    assert order == _NAV_ORDER


def test_hub_routes_all_six_views_in_nav_order():
    js = _read("hub.js")
    views = re.search(r"const VIEWS = \[(.*?)\];", js).group(1)
    assert re.findall(r"'([\w-]+)'", views) == _NAV_ORDER
    assert "window.HubTaxYear.init()" in js


def test_server_serves_every_view_asset():
    from finance_hub import server

    for name in ("tax-year.css", "tax-year.js"):
        assert name in server._ASSETS, name
    for view in _VIEW_PREFIXES:
        assert f"{view}.css" in server._ASSETS and f"{view}.js" in server._ASSETS, view


def test_shell_loads_the_taxes_assets_before_the_hub_script():
    shell = _read("shell.html")
    stylesheets = re.findall(r'<link rel="stylesheet" href="/assets/([\w.-]+)">', shell)
    assert "tax-year.css" in stylesheets
    assert stylesheets.index("retirement.css") < stylesheets.index("tax-year.css") < stylesheets.index("journal.css")
    scripts = re.findall(r'<script src="/assets/([\w.-]+)"></script>', shell)
    assert scripts.index("tax-year.js") < scripts.index("hub.js")


def test_budget_plan_view_has_year_switch_and_action_buttons():
    shell = _read("shell.html")
    for element_id in (
        "bp-prev-year", "bp-next-year", "bp-year-label",
        "bp-fill-suggestions", "bp-save", "bp-unsaved", "bp-status", "bp-table",
    ):
        assert f'id="{element_id}"' in shell


def test_shell_wires_up_all_seven_journal_tabs():
    shell = _read("shell.html")
    for tab in ("import", "review", "transfers", "close", "post", "rules", "accounts"):
        assert f'data-tab="{tab}"' in shell


def test_no_duplicate_element_ids_in_the_shell():
    """Regression guard: the standalone budget and portfolio dashboards both
    used id="window-error" before consolidation; portfolio's was renamed to
    pf-window-error so the two views can share one document."""
    shell = _read("shell.html")
    ids = re.findall(r'id="([a-zA-Z0-9_-]+)"', shell)
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    assert not duplicates


def test_css_files_scope_every_selector_under_their_view_namespace():
    """The three original dashboards defined 17 class names in common (.card,
    .panel, .tab, .stat, ...), so every selector in a per-view stylesheet
    must be scoped under that view's namespace or they'd collide now that
    all three share one page. Only theme.css may define bare/global rules."""
    for view, prefix in _VIEW_PREFIXES.items():
        css = _read(f"{view}.css")
        for line in css.splitlines():
            line = line.strip()
            if not line or line.startswith("/*") or line.startswith(("@media", "@container")) or line == "}":
                continue
            if "{" not in line:
                continue
            selector_part = line.split("{", 1)[0]
            for selector in selector_part.split(","):
                selector = selector.strip()
                if selector:
                    assert selector.startswith(prefix), f"{view}.css: unscoped selector {selector!r}"


def test_no_phone_layouts_and_the_page_keeps_a_desktop_minimum():
    """NOFACE is desktop only: no viewport media query under 640 px, and the
    page scrolls sideways below that width instead of squeezing."""
    narrow = []
    for css in sorted(_ASSETS.glob("*.css")):
        for width in re.findall(r"@media[^{]*max-width:\s*(\d+)px", _read(css.name)):
            if int(width) < 640:
                narrow.append((css.name, int(width)))
    assert narrow == []
    assert re.search(r"body\s*\{[^}]*min-width:\s*640px", _read("base.css"))


def test_view_scripts_load_nothing_from_the_network():
    """Every view script talks only to the hub's own /api routes."""
    for view in _VIEW_PREFIXES:
        for name in (f"{view}.js", f"{view}.css"):
            text = _read(name)
            assert not re.search(r"""(?:https?:)?//[\w.-]+\.[a-z]{2,}/""", text.replace("http://www.w3.org/2000/svg", "")), name
    js = _read("tax-year.js")
    assert not re.search(r"\bimport\s*\(|XMLHttpRequest|new WebSocket|EventSource", js)
    for url in re.findall(r"fetch\(\s*([^,)]+)", js):
        assert url.strip().startswith(("'/api/", "url")), url
    assert "'/api/tax-year/payload'" in js
    assert "'/api/tax-year/inputs'" in js


def test_tax_year_view_follows_the_contract_and_the_design_tokens():
    js = _read("tax-year.js")
    css = _read("tax-year.css")
    assert "window.HubTaxYear" in js and "init" in js
    # The year starts from the top bar's "as of" date, not a remembered pick.
    assert "window.HubAsOf" in js and "'noface.taxYear'" not in js
    assert "schema_version = 1" in js
    assert "method: 'POST'" in js
    for text in ("Not tax advice.", "limits are announced, not final.", "Enter your room", "Enter room",
                 "Couldn't load your tax room.", "Try again", "transactions counted",
                 "Your history gives", "Filled in from your first FHSA contribution"):
        assert text in js + _read("shell.html"), text
    # Registered accounts come from the Portfolio export; the tab no longer
    # marks Ledger accounts.
    for text in ("Registered accounts in the Ledger", "journal_accounts", "ledger_accounts"):
        assert text not in js, text
    for text in (js, css):
        assert not re.search(r"#[0-9a-fA-F]{3,8}\b\s*[;,)]", text)
        assert not re.search(r"\b(?:rgba?|hsla?|oklch)\(", text)
        assert "font-family" not in text
    assert not re.search(r"""\sstyle\s*=\s*["']""", js)
    # No text under 12px: every font size comes from the --text-* scale.
    for size in re.findall(r"font-size:\s*([^;}]+)", css):
        assert size.strip().startswith("var(--text-"), size
    assert "prefers-reduced-motion" in css


def test_tax_year_picks_the_year_from_a_labelled_dropdown():
    """The Taxes header chooses the year with one labelled <select>, not buttons."""
    shell = _read("shell.html")
    js = _read("tax-year.js")
    assert '<label for="ty-year">Tax year</label><select class="nf-input ty-year-select" id="ty-year">' in shell
    assert 'class="nf-seg ty-years"' not in shell
    assert "$('ty-year').addEventListener('change'" in js
    assert "<option value=" in js
    assert "button[data-year]" not in js and "data-year=" not in js

def _tax_year_tables(payload: dict) -> dict:
    """Draw the Taxes tab from one payload in Node; return the tables' HTML."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node isn't installed")
    harness = Path(__file__).parent / "js" / "tax_year_render.js"
    run = subprocess.run(
        [node, str(harness), str(_ASSETS / "tax-year.js")],
        input=json.dumps(payload), capture_output=True, text=True, timeout=30, check=True,
    )
    return json.loads(run.stdout)


def _column(html: str, index: int) -> dict[str, str]:
    """The text of one body column, by account kind."""
    cells = {}
    for kind, row in re.findall(r'<tr data-kind="(\w+)"[^>]*>(.*?)</tr>', html, re.S):
        tds = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
        cells[kind] = re.sub(r"<[^>]+>", "", tds[index]).strip()
    return cells


def test_tax_year_shows_true_zero_amounts_as_a_dash():
    """An amount that is exactly 0 reads "—" in a figure, never "None" or "$0"."""
    payload = json.loads((Path(__file__).parent / "fixtures" / "tax_year_payload.json").read_text(encoding="utf-8"))
    tables = _tax_year_tables(payload)
    room_withdrawn = _column(tables["room"], 2)
    life_withdrawn = _column(tables["lifetime"], 1)
    assert room_withdrawn["rrsp"] == "—" and room_withdrawn["fhsa"] == "—"
    assert room_withdrawn["tfsa"] == "$4,000"
    assert life_withdrawn["rrsp"] == "—" and life_withdrawn["fhsa"] == "—"
    assert life_withdrawn["tfsa"] == "$10,000"
    for html in tables.values():
        assert ">None<" not in html and ">$0<" not in html
    assert "'None'" not in _read("tax-year.js")


def test_every_view_shows_a_true_zero_figure_as_a_dash():
    """Each view's figure formatters turn an exact zero into a dash, while
    prose and chart axes keep "$0"."""
    rules = {
        "budget.js": ["const money = v => isZero(v) ? '—' : moneyText(v);",
                      "const cents = v => isZero(v) ? '—' : centsText(v);",
                      "const signed = v => isZero(v) ? '—' : signedText(v);",
                      "y:{ticks:{callback:v=>moneyText(v)}}"],
        "journal.js": ["const money=v=>isZero(v)?'—':moneyText(v);",
                       "const signedMoney=v=>isZero(v)?'—':"],
        "portfolio.js": ["const cad = v => isZero(v) ? '—' : CAD.format(v);",
                         "const signedCad = v => isZero(v) ? '—' :"],
        "retirement.js": ["const money = value => isZero(value) ? '—' : moneyText(value);",
                          "ticks:{callback:value => moneyText(value)}"],
        "budget-plan.js": ["const moneyTotal = value => isZero(value) ? '—' : MONEY_TOTAL.format(value);",
                           "const gridTotal = value => isZero(value) ? '—' : MONEY_INPUT.format(value);"],
        "scenarios.js": ["? '—' : SIGNED_MONEY.format(value);"],
        "tax-year.js": ["Math.abs(Number(value)) >= 0.005 ? moneyText(value) : '—'"],
    }
    for name, needles in rules.items():
        js = _read(name)
        for needle in needles:
            assert needle in js, (name, needle)


def test_portfolio_units_use_thousands_separators():
    """Holdings units read 12,345.68, not 12345.6789."""
    js = _read("portfolio.js")
    assert "const UNITS = new Intl.NumberFormat('en-CA', {minimumFractionDigits:2,maximumFractionDigits:2});" in js
    assert "UNITS.format(p.units)" in js
    assert "p.units.toFixed(" not in js


def test_budget_js_calls_the_payload_api_not_a_global():
    js = _read("budget.js")
    assert "/api/budget/payload" in js
    assert "window.BUDGET_DATA" not in js


def test_budget_cash_flow_renders_surplus_as_bars():
    js = _read("budget.js")
    assert "{type:'bar',label:'Surplus'" in js
    assert "{label:'Income'" in js
    assert "{label:'Spending'" in js


def test_budget_balance_sheet_displays_cents_without_changing_other_money_formats():
    js = _read("budget.js")
    assert "const BALANCE_CAD = new Intl.NumberFormat('en-CA', {style:'currency',currency:'CAD',minimumFractionDigits:2,maximumFractionDigits:2});" in js
    assert "const centsText = v => BALANCE_CAD.format(v||0);" in js
    assert "$('asset-total').textContent=cents(B.total_assets)" in js
    assert "$('liability-total').textContent=cents(B.total_liabilities)" in js
    assert "<strong>${cents(item.balance)}</strong>" in js
    assert "const moneyText = v => CAD.format(v||0);" in js


def test_budget_category_detail_headings_are_sortable():
    shell = _read("shell.html")
    js = _read("budget.js")
    for key in ("category", "actual", "compare", "delta"):
        assert f'data-detail-sort="{key}"' in shell
    assert "categorySortDirection" in js
    assert "setAttribute('aria-sort'" in js


def test_budget_presents_investment_results_separately_from_operating_income():
    shell = _read("shell.html")
    js = _read("budget.js")
    for element_id in ("income", "investment-income", "income-combined"):
        assert f'id="{element_id}"' in shell
    assert "Operating income" in shell
    assert "Operating surplus / deficit" in shell
    assert "Investment gain / loss" in shell
    assert "investmentContext" in js
    assert "row.kind==='investment'" in js
    assert "Investment gain / loss is unbudgeted" in js


def test_budget_progress_colour_follows_favourable_variance_sign():
    js = _read("budget.js")
    css = _read("budget.css")
    # The sign of the variance picks a class; the stylesheet maps it to the
    # gain / loss tokens (neutral, at zero variance, stays accent).
    assert "delta>0?'positive':delta<0?'negative'" in js
    assert re.search(r"\.view-budget \.progress span\.positive \{[^}]*var\(--color-gain\)", css)
    assert re.search(r"\.view-budget \.progress span\.negative \{[^}]*var\(--color-loss\)", css)


def test_budget_actual_legend_has_an_explicit_normal_income_colour():
    js = _read("budget.js")
    assert "const item=sortedRows[context.dataIndex]" in js
    assert ":NFChart.color('accent')" in js
    assert "generateLabels:categoryLegendLabels" in js
    assert "item.datasetIndex===0" in js
    assert "fillStyle:NFChart.color('accent'),strokeStyle:NFChart.color('accent')" in js
    assert not re.search(r"#[0-9a-fA-F]{6}", js)


def test_spending_donut_uses_every_positive_category_with_stable_colours():
    js = _read("budget.js")
    css = _read("budget.css")
    shell = _read("shell.html")

    assert "row.kind==='expense'&&row.actual>0" in js
    assert "slice(0,8)" not in js
    # Colours follow rank by amount: slots 1-8 in order, never cycled or hashed.
    assert "NFChart.categorical(index)" in js
    assert "sort((a,b)=>b.actual-a.actual||a.category.localeCompare(b.category))" in js
    assert "hash" not in js
    assert "context.parsed/total*100" in js
    assert 'id="spending-legend"' in shell
    assert re.search(r"\.view-budget \.spending-legend \{[^}]*overflow-y: auto", css)


def test_budget_transaction_drawer_is_period_aware_and_edits_journal_rows():
    js = _read("budget.js")
    shell = _read("shell.html")

    assert "/api/budget/transactions" in js
    assert "TX_PAGE_SIZE = 100" in js
    assert "comparisonKeys" in js
    # Edits fetch the raw row for the conflict check, then save any Journal row.
    assert "/api/journal/row?row=" in js
    assert "any_row:true" in js
    assert "expected:{" in js
    assert "[deleted]" in js
    # Edit buttons stack in a div (not a flex <td>) so the row fits the drawer.
    assert '<td><div class="tx-edit-actions">' in js
    assert re.search(r"\.view-budget \.tx-edit-actions \{[^}]*flex-direction: column", _read("budget.css"))
    # The sheet is the shared drawer, shown by an .open class that JS toggles.
    assert 'class="nf-drawer"' in shell
    assert "classList.add('open')" in js and "classList.remove('open')" in js
    for element_id in (
        "tx-backdrop", "tx-start", "tx-end", "tx-category", "tx-account",
        "tx-search", "tx-body", "tx-prev", "tx-next",
    ):
        assert f'id="{element_id}"' in shell


def test_budget_savings_rate_names_its_operating_income_basis():
    shell = _read("shell.html")
    assert '<div class="rate-basis">of operating income</div>' in shell


def test_portfolio_js_retains_return_window_behaviour():
    js = _read("portfolio.js")
    assert "/api/portfolio/payload" in js
    assert "timeWeightedReturn" in js
    assert "annualizedTwr" in js
    assert "moneyWeightedReturn" not in js


def test_portfolio_value_tooltip_shows_net_contributions():
    js = _read("portfolio.js")
    assert "D.external_flows" in js
    assert "labelColor: ctx =>" in js
    # The contributions colour comes from the tokens via NFChart, and the hover
    # dot, the hover line and the tooltip swatch all use that one colour.
    assert re.search(r"contribColor = NFChart\.color\('[\w-]+'\)", js)
    assert "pointHoverBackgroundColor: contribColor" in js
    assert "getActiveElements().length ? contribColor : 'transparent'" in js
    assert "ctx.datasetIndex ? contribColor : valueColor" in js
    # Contributions line is drawn only while hovering the chart.
    assert "label: 'Net contributions', data: contributed, borderColor: 'transparent'" in js
    assert "afterEvent: chart =>" in js


def test_portfolio_charts_take_every_colour_from_nfchart():
    js = _read("portfolio.js")
    assert "PALETTE" not in js
    assert not re.search(r"""['"]#[0-9a-fA-F]{3,8}['"]""", js)
    assert not re.search(r"\b(?:rgba?|hsla?|oklch)\(", js)
    # Allocation slices use the fixed categorical slots, never cycled: buckets
    # past the eighth fold into one slice in the "other" colour.
    assert "NFChart.categorical(i)" in js
    assert "NFChart.color('other')" in js


def test_portfolio_js_wires_refresh_and_status_polling():
    js = _read("portfolio.js")
    assert "/api/portfolio/refresh" in js
    assert "/api/portfolio/status" in js


def test_journal_import_has_a_separate_portfolio_upload_box():
    js = _read("journal.js")
    assert 'id="pi-dropzone"' in js
    assert "/api/portfolio/import/preview" in js
    assert "'/api/portfolio/import'" in js


def test_portfolio_uses_the_renamed_window_error_id():
    assert 'id="pf-window-error"' in _read("shell.html")
    assert "pf-window-error" in _read("portfolio.js")


def _element_with_class(html: str, start: int, cls: str) -> str:
    """Return the outer HTML of the first element at or after `start` whose
    class list holds `cls`, matched to its own closing tag."""
    opening = re.compile(r'<(\w+)\b[^>]*\bclass="(?:[^"]*\s)?' + re.escape(cls) + r'(?:\s[^"]*)?"[^>]*>')
    match = opening.search(html, start)
    assert match is not None, cls
    tag, depth = match.group(1), 0
    for token in re.finditer(rf"<(/?){tag}\b[^>]*>", html[match.start():]):
        depth += -1 if token.group(1) else 1
        if depth == 0:
            return html[match.start():match.start() + token.end()]
    raise AssertionError(f"unclosed <{tag}> for {cls}")


def test_portfolio_value_and_gain_are_headline_tiles():
    shell = _read("shell.html")
    view = _element_with_class(shell, shell.index('id="view-portfolio"') - 40, "view-portfolio")
    # The first stat row in the view is the headline: both figures are stats in it,
    # ahead of the return window and every other panel.
    stats = _element_with_class(view, 0, "nf-stats")
    assert view.index(stats) < view.index('id="window-start"')
    for label, element_id in (("Total portfolio value", "total-value"), ("Accrued gain", "gain-badge")):
        assert re.search(
            rf'class="nf-stat-label">{label}</span>(?:<button type="button" class="nf-drill pf-drill"[^>]*>)?'
            rf'<span class="nf-stat-value" id="{element_id}"', stats
        ), label
    assert stats.count('class="nf-stat"') == 7
    assert 'class="header"' not in shell


def test_retirement_js_wires_defaults_forecast_and_local_persistence():
    js = _read("retirement.js")
    assert "/api/retirement/defaults" in js
    assert "/api/retirement/forecast" in js
    assert "financeHub.retirement.v3" in js
    assert "financeHub.retirement.v2" in js
    assert "if (!data.probabilistic)" in js
    assert "restart NOFACE" in js
    assert "localStorage" in js
    assert "MONEY_INPUT" in js
    assert "replace(/,/g, '')" in js
    apply_benefits = re.search(
        r"function applyCppOasEstimate\(estimate\) \{(.*?)\n  \}", js, re.DOTALL
    )
    assert apply_benefits is not None
    assert "removeDuplicatedCppOasBaseIncome();" in apply_benefits.group(1)
    assert "$('rt-income').value = MONEY_INPUT.format(estimate.annual)" not in js
    shell = _read("shell.html")
    for element_id in ("rt-portfolio", "rt-spending", "rt-income", "rt-contribution"):
        assert re.search(rf'id="{element_id}"[^>]+data-money', shell)
    assert re.search(r'id="rt-start-date"[^>]+type="date"', shell)
    assert re.search(r'id="rt-birth-date"[^>]+type="date"', shell)
    assert 'id="rt-plan-age"' in shell
    assert 'id="rt-volatility"' in shell
    assert 'id="rt-success-probability"' in shell
    assert 'id="rt-income-streams"' in shell
    assert 'id="rt-spending-phases"' in shell
    assert 'id="rt-one-time-events"' in shell
    assert "CPP and OAS use published average and maximum amounts" in shell
    for element_id in (
        "rt-tax-exempt-card", "rt-tax-exempt-total", "rt-tax-exempt-share",
    ):
        assert f'id="{element_id}"' in shell
    assert "Forecast basis" not in shell


def test_retirement_shows_cpp_oas_calculation_and_retirement_chart_marker():
    shell = _read("shell.html")
    js = _read("retirement.js")
    css = _read("retirement.css")

    for element_id in (
        "rt-benefit-title",
        "rt-cpp-basis",
        "rt-cpp-adjustment",
        "rt-cpp-start",
        "rt-cpp-monthly",
        "rt-oas-basis",
        "rt-oas-adjustment",
        "rt-oas-start",
        "rt-oas-monthly",
        "rt-benefit-annual",
    ):
        assert f'id="{element_id}"' in shell

    for element_id in ("rt-cpp-basis", "rt-oas-basis"):
        assert re.search(rf'id="{element_id}"[^>]+data-benefit-field', shell)
    for element_id in ("rt-cpp-start", "rt-oas-start"):
        assert re.search(rf'id="{element_id}"[^>]+type="date"[^>]+data-benefit-field', shell)
    for element_id in (
        "rt-retirement-age-note", "rt-cpp-start-age", "rt-oas-start-age",
    ):
        assert f'id="{element_id}"' in shell
    assert "retirementMarkerPlugin" in js
    assert "retirementMarker:{xValue:retirementOffset" in js
    assert "A dotted line marks retirement" in js
    assert "const markerColor = NFChart.color(" in js
    assert "kind:'cpp_oas_estimate'" in js
    assert "syncCppOasForecast" in js
    assert "Payout age" in js
    assert "Retirement age" in js
    assert "input.addEventListener('change'" in js
    assert "$('rt-cpp-start').min" not in js
    assert "$('rt-oas-start').min" not in js
    assert "dated income streams update automatically" in js
    assert ".view-retirement .benefit-calculator" in css


def test_retirement_withdrawal_order_shows_sources_and_a_compact_year_table():
    shell = _read("shell.html")
    js = _read("retirement.js")
    css = _read("retirement.css")
    assert re.search(r'<canvas id="rt-sources-chart" role="img" aria-label="[^"]+"', shell)
    assert 'id="rt-years-partial"' in shell
    table = re.search(r'<table class="nf-table rt-years-table">.*?</thead>', shell, re.DOTALL)
    assert table is not None
    assert table.group(0).count("<th ") == 8
    # A start date in the Age cell stretched the column; part years are footnoted.
    assert "open.textContent = ageLabel(row);" in js and "age.append(open);" in js
    assert "sourcesChart.destroy()" in js
    assert "replace(/^-0\\.0$/, '0.0')" in js
    assert "container-type: inline-size" in css
    assert "rt-order-long" not in js + css


def test_retirement_takes_every_colour_and_font_from_the_tokens():
    js = _read("retirement.js")
    css = _read("retirement.css")
    for text in (js, css):
        assert not re.search(r"""['"]?#[0-9a-fA-F]{3,8}\b['"]?\s*[;,)]""", text)
        assert not re.search(r"\b(?:rgba?|hsla?|oklch)\(", text)
        assert "font-family" not in text
    assert "getComputedStyle" not in js
    assert "NFChart.color('warn')" in js and "NFChart.color('gain')" in js
    assert "Chart.defaults.font.family" in js


def test_journal_takes_every_colour_and_font_from_the_tokens_and_has_no_inline_styles():
    js = _read("journal.js")
    css = _read("journal.css")
    for text in (js, css):
        assert not re.search(r"\b(?:rgba?|hsla?|oklch)\(", text)
        assert "font-family" not in text
    assert not re.search(r"#[0-9a-fA-F]{3,8}\s*[;,)]", css)
    assert not re.search(r"""\sstyle\s*=\s*["']""", js)
    # Visibility toggles, the toast's included, use the hidden attribute.
    assert ".style.display" not in js
    assert "var(--font-mono)" in css  # raw bank descriptions and date samples


def test_combobox_menu_takes_its_look_from_theme_css():
    js = _read("combobox.js")
    theme = _read("theme.css")
    assert "menu.style.left" not in js and "menu.style.top" not in js
    assert "--combo-left" in js and "var(--combo-left" in theme
    assert ".combo-menu {" in theme


def test_journal_js_no_longer_offers_to_regenerate_a_static_dashboard():
    js = _read("journal.js")
    assert "/api/dashboard/regenerate" not in js
    assert "regenerate" not in js.lower()


def test_journal_js_calls_expected_api_endpoints():
    js = _read("journal.js")
    for endpoint in (
        "/api/accounts", "/api/transactions", "/api/rules", "/api/transfers/suggested",
        "/api/import/sniff", "/api/import/mapping", "/api/import/commit",
        "/api/transactions/categorize", "/api/transactions/status", "/api/transactions/candidates",
        "/api/transfers/confirm", "/api/transfers/unlink",
        "/api/month-close", "/api/month-close/preview", "/api/month-close/stage",
        "/api/post/preview", "/api/post", "/api/batches",
    ):
        assert endpoint in js, endpoint


def test_hub_sends_a_heartbeat_so_the_server_can_detect_the_tab_closing():
    js = _read("hub.js")
    assert "/api/heartbeat" in js
    assert "method: 'POST'" in js
    assert "setInterval" in js


def test_hub_initializes_budget_plan_and_guards_hash_navigation():
    js = _read("hub.js")
    assert "'budget-plan'" in js
    assert "window.HubBudgetPlan.init()" in js
    assert "hasUnsavedChanges" in js
    assert "isSaving" in js
    assert "discardChanges" in js
    assert "confirm(" in js


def test_budget_plan_controller_covers_races_invalid_input_and_safe_fill():
    js = _read("budget-plan.js")
    assert "/api/budget-plan/payload" in js
    assert "/api/budget-plan/save" in js
    assert "window.HubBudgetPlan" in js
    assert "requestSequence" in js
    assert "saveSequence" in js
    assert "Number.isFinite" in js
    assert "classes.push('invalid')" in js
    assert "cell.saved == null && cell.suggested != null" in js
    assert "hasStagedEdit" in js
    assert "original !== value" in js
    assert "method: 'POST'" in js
    assert "function toast(" in js


def test_status_bar_only_clears_once_no_cell_is_left_invalid():
    """setInvalidInput used to reset the status bar by comparing its text to
    the literal 'Enter a valid number.' string, so fixing one invalid cell
    could mask that a different cell was still invalid. It must instead
    check whether any cell anywhere in the grid is still invalid."""
    js = _read("budget-plan.js")
    assert "function anyInvalid(" in js
    assert "if (!anyInvalid())" in js
    assert "$('bp-status').textContent === 'Enter a valid number.'" not in js


def test_change_year_rejects_requests_outside_the_servers_accepted_range():
    js = _read("budget-plan.js")
    assert "requested < 1900 || requested > 9999" in js


def test_year_label_resyncs_to_the_actual_year_after_a_failed_load():
    """changeYear used to commit to the new year immediately, and a failed
    load never updated bp-year-label, so a failed prev/next-year click left
    the label showing a year that no longer matched internal state."""
    js = _read("budget-plan.js")
    assert "if (plan) year = plan.year;" in js


def test_journal_review_keeps_its_scroll_position_across_a_row_edit():
    js = _read("journal.js")
    assert "captureViewPosition" in js
    assert "restoreViewPosition" in js
    assert "scrollTop" in js
    assert "preventScroll:true" in js  # focus must not fight the restore
    assert 'id="rv-table-wrap"' in js
    assert "repaintReviewTable" in js


def test_shell_header_shows_noface_brand():
    shell = _read("shell.html")
    assert "NOFACE" in shell
    assert "Net-worth, Outflows, Financial Accounts, Cashflow &amp; Expenses" in shell
    assert "brand-mark" in shell


def test_toast_starts_hidden_and_scripts_toggle_the_hidden_attribute():
    shell = _read("shell.html")
    assert re.search(r'<div class="toast" id="toast"[^>]*\bhidden\b', shell)
    for name in ("journal.js", "budget-plan.js"):
        assert ".style.display" not in _read(name)


def test_theme_reads_the_role_tokens_directly():
    theme = _read("theme.css")
    # The migration aliases (--bg, --panel, --line, --mint, ...) are gone; every
    # sheet reads the design.md roles from tokens.css.
    for alias in ("--bg", "--panel", "--panel2", "--line", "--text", "--muted", "--mint",
                  "--blue", "--gold", "--red", "--surface", "--surface2", "--border", "--green"):
        assert not re.search(rf"(?<![\w-]){alias}(?![\w-])\s*:", theme), alias
        for name in ("theme.css", "budget.css", "budget-plan.css", "portfolio.css",
                     "retirement.css", "tax-year.css", "journal.css", "shell.html"):
            assert f"var({alias})" not in _read(name), (alias, name)


def test_settings_drawer_is_wired_into_the_shell():
    shell = _read("shell.html")
    assert 'id="hub-settings-open"' in shell and 'aria-label="Settings"' in shell
    assert 'id="hub-settings"' in shell and 'role="dialog"' in shell
    assert '<script src="/assets/settings.js"></script>' in shell
    js = _read("settings.js")
    for route in ("/api/settings", "/api/settings/data-folder", "/api/settings/data-folder/check",
                  "/api/settings/restart"):
        assert route in js
    assert "noface:update" in js and "noface:update" in _read("hub.js")


# ------------------------------------------------ keyboard review and Ctrl+K --

def _node_json(harness: str, script: str, stdin: str = "") -> object:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node isn't installed")
    run = subprocess.run(
        [node, str(Path(__file__).parent / "js" / harness), str(_ASSETS / script)],
        input=stdin, capture_output=True, text=True, timeout=30, check=True,
    )
    return json.loads(run.stdout)


def test_journal_review_works_from_the_keyboard():
    """J and K move, Enter accepts the guess, 1 to 9 pick from the ranked
    categories (only real accounts count), Esc stops; none of it fires in a
    text field, with Ctrl held, or while a dialog is open."""
    steps = _node_json("journal_keyboard.js", "journal.js")
    by = [(s["key"], [c["path"].rsplit("/", 1)[1] for c in s["calls"]], s["active"]) for s in steps]
    assert by[0] == ("j", ["candidates"], "a")
    assert steps[0]["picks"] == ["Food", "Dining"]
    # In a text field, with Ctrl, and under an open dialog the key does nothing.
    for step in steps[1:4]:
        assert step["prevented"] is False and step["calls"] == [] and step["active"] == "a"
    enter = steps[4]
    assert enter["calls"][0]["body"] == {"fingerprints": ["a"], "category": "Food", "note": "Groceries", "learn": True}
    assert enter["active"] == "b" and enter["picks"] == ["Dining", "Food"]
    assert steps[5]["calls"] == []  # row b has no guess to accept
    pick = steps[6]
    assert pick["calls"][0]["body"] == {"fingerprints": ["b"], "category": "Food", "note": "", "learn": True}
    assert pick["active"] == "c"
    assert by[7][2] == "b"
    assert steps[8]["calls"] == []  # 9 is past the end of b's picks
    assert steps[9]["active"] is None and steps[9]["picks"] is None
    assert steps[10]["calls"] == [] and steps[10]["prevented"] is False


def test_review_shows_a_key_legend_and_marks_the_active_row():
    js = _read("journal.js")
    css = _read("journal.css")
    assert 'id="rv-keys"' in js
    for key in ("<kbd>J</kbd>", "<kbd>K</kbd>", "<kbd>Enter</kbd>", "<kbd>1</kbd> to <kbd>9</kbd>", "<kbd>Esc</kbd>", "<kbd>Ctrl</kbd>+<kbd>K</kbd>"):
        assert key in js, key
    assert ".view-journal .nf-table tr.rv-active" in css
    assert ".view-journal .rv-pick " in css or ".view-journal .rv-pick {" in css


def test_review_rows_are_selected_from_the_keyboard_and_stack_on_the_toolbar():
    """X selects the keyboard row and Shift+J/K select while moving; the
    toolbar shows only while rows are selected, with the count, the signed
    total and a stack of up to three cards (the latest on top). C goes to the
    toolbar's category box, Esc clears the selection before it stops, and the
    toolbar's Apply and Ignore post every selected row, then clear."""
    steps = _node_json("journal_selection.js", "journal.js")
    assert steps[0]["bar"]["hidden"] is True
    assert steps[1]["selected"] == [] and steps[1]["bar"]["hidden"] is True
    two = steps[2]
    assert two["selected"] == ["a"] and two["bar"]["hidden"] is False
    assert two["bar"]["count"] == "1 selected" and two["bar"]["total"] == "-$50.00"
    assert two["bar"]["top"] == "EXAMPLE MARKET" and two["bar"]["cards"] == 1 and two["bar"]["dropped"] is True
    assert steps[3]["active"] == "b" and steps[3]["selected"] == ["a", "b"]
    assert steps[3]["bar"]["top"] == "NEW PLACE" and steps[3]["bar"]["cards"] == 2
    four = steps[4]
    assert four["selected"] == ["a", "b", "c"] and four["bar"]["total"] == "-$65.35" and four["bar"]["cards"] == 3
    assert steps[5]["selected"] == ["a", "b"] and steps[5]["bar"]["count"] == "2 selected"
    assert steps[6]["prevented"] is False and steps[6]["selected"] == ["a", "b"]  # typing: ignored
    assert steps[7]["focused"] == "#rv-bulk-category" and steps[7]["prevented"] is True
    assert steps[8]["selected"] == [] and steps[8]["bar"]["hidden"] is True and steps[8]["active"] == "c"
    assert steps[9]["active"] is None
    assert steps[10]["prevented"] is False and steps[10]["focused"] is None
    assert steps[12]["active"] == "a" and steps[12]["selected"] == ["a"]  # Shift+K at the top
    assert steps[13]["active"] == "b" and steps[13]["selected"] == ["a"]  # plain J only moves
    assert steps[15]["calls"] == [] and steps[15]["selected"] == ["a", "b"]  # not an account
    apply = steps[16]
    assert apply["calls"] == [{"path": "/api/transactions/categorize",
                               "body": {"fingerprints": ["a", "b"], "category": "Dining", "note": "", "learn": True}}]
    assert apply["selected"] == [] and apply["bar"]["hidden"] is True
    ignore = steps[19]
    assert ignore["calls"] == [{"path": "/api/transactions/status", "body": {"fingerprints": ["c"], "status": "ignored"}}]
    assert ignore["bar"]["hidden"] is True
    assert all(s["bar"]["unignoreHidden"] for s in steps)  # no ignored row was selected


def test_selection_toolbar_is_marked_up_and_respects_reduced_motion():
    js = _read("journal.js")
    css = _read("journal.css")
    assert 'id="rv-selbar" role="region" aria-label="Selected rows" hidden' in js
    assert 'id="rv-selbar-summary" aria-live="polite"' in js
    assert 'class="rv-bulk"' not in js and "Apply to selected" not in js
    for key in ("<kbd>X</kbd> select", "<kbd>Shift</kbd>+<kbd>J</kbd>", "<kbd>C</kbd> category"):
        assert key in js, key
    assert ".view-journal .nf-table tr.rv-selected" in css
    assert css.index("tr.rv-selected > *") < css.index("tr.rv-active > *")  # the keyboard row wins
    assert "position: sticky" in css.split(".view-journal .rv-selbar {", 1)[1].split("}", 1)[0]
    reduced = css.split("@media (prefers-reduced-motion: reduce)", 1)[1]
    assert ".rv-selbar" in reduced and ".rv-stack-card--new" in reduced and "animation: none" in reduced
    theme = _read("theme.css")
    for name in ("nf-rise-in", "nf-drop-in"):
        assert name in css
        frames = re.search(rf"@keyframes {name} \{{(.*)\}}", theme).group(1)
        assert set(re.findall(r"([\w-]+):", frames)) <= {"opacity", "transform"}


def test_command_bar_finds_tabs_accounts_and_transactions():
    out = _node_json("command_bar.js", "command-bar.js", json.dumps(["", "tax", "groc", "journal rev", "zzz"]))
    results = out["results"]
    assert results[""][:6] == [f"Tab|Go to {t}" for t in ("Report", "Budget", "Portfolio", "Retirement", "Taxes", "Journal")]
    assert all(not r.startswith("Account|") for r in results[""])
    assert results["tax"][0] == "Tab|Go to Taxes"
    assert results["tax"][-1] == "Search|Find transactions: tax"
    assert results["groc"] == ["Account|Transactions in Groceries", "Search|Find transactions: groc"]
    assert results["journal rev"][0] == "Journal step|Journal: Review"
    assert results["zzz"] == ["Search|Find transactions: zzz"]
    assert out["plainK"] is False and out["ctrlK"] is True and out["openAfterCtrlK"] is True
    assert out["log"] == [
        "open", "close", "nav:journal", 'find:{"account":"Groceries"}',
        "open", "close", "nav:journal", 'find:{"q":"dentist"}',
        "open", "close", "nav:tax-year",
    ]


def test_command_bar_is_a_modal_dialog_loaded_after_the_hub():
    shell = _read("shell.html")
    assert '<dialog class="hub-cmd" id="hub-cmd"' in shell
    assert 'role="combobox"' in shell and 'role="listbox"' in shell
    scripts = re.findall(r'<script src="/assets/([\w.-]+)"></script>', shell)
    assert scripts.index("journal.js") < scripts.index("hub.js") < scripts.index("command-bar.js")
    theme = _read("theme.css")
    assert ".hub-cmd::backdrop" in theme
    # The top bar stays as design.md locks it: six tabs and the Settings button.
    nav = re.search(r'<nav class="hub-nav"[^>]*>(.*?)</nav>', shell, re.DOTALL).group(1)
    assert nav.count("<button") == 6


# ------------------------------------------------------- one "as of" date --

def test_top_bar_has_one_as_of_date_that_four_tabs_follow():
    shell = _read("shell.html")
    top = shell[shell.index('<header class="hub-top">'):shell.index("</header>")]
    assert '<label for="hub-asof">As of</label>' in top
    assert '<input class="nf-input" type="date" id="hub-asof"' in top
    assert 'id="hub-asof-today" hidden>Today</button>' in top
    assert top.index('id="hub-asof"') < top.index('id="hub-settings-open"')
    assert shell.index('src="/assets/as-of.js"') < shell.index('src="/assets/budget.js"')
    # Each tab keeps its own control as an override, with a way back.
    for follow, js in (("report-asof-follow", "budget.js"), ("pf-asof-follow", "portfolio.js"),
                       ("ty-asof-follow", "tax-year.js")):
        assert f'id="{follow}" hidden>Use the top-bar date</button>' in shell, follow
        assert f"$('{follow}')" in _read(js), follow
        assert "window.HubAsOf" in _read(js), js
    retirement = _read("retirement.js")
    assert "window.HubAsOf" in retirement and "?as_of=" in retirement
    hub = _read("hub.js")
    assert "'noface:asof'" in hub
    for view in ("'budget'", "'portfolio'", "'retirement'", "'tax-year'"):
        assert view in hub[hub.index("FOLLOWS_AS_OF"):hub.index("'noface:asof'")], view
    css = _read("theme.css")
    assert ".hub-asof {" in css and ".asof-follow {" in css
    design = Path(__file__).parents[2] / "design.md"
    if design.is_file():  # design.md is not in the public snapshot
        assert "As of date in the top bar" in design.read_text(encoding="utf-8")


def test_as_of_date_defaults_to_today_and_never_goes_past_it():
    out = _node_json("as_of.js", "as-of.js")
    steps = {s["label"]: s for s in out["steps"]}
    assert steps["start"]["get"] == "2026-12-26" and steps["start"]["todayHidden"] is True
    assert steps["start"]["max"] == "2026-12-26"
    # Early digits of a typed year don't move the tabs; the date waits to settle.
    assert steps["typed year 2"]["fired"] == 0
    assert steps["typed, not settled"]["fired"] == 0
    assert steps["settled"]["get"] == "2025-06-30" and steps["settled"]["todayHidden"] is False
    assert steps["settled"]["stored"] == "2025-06-30"
    assert steps["same date again"]["fired"] == 1  # no change, no redraw
    assert steps["future"]["get"] == "2026-12-26" and steps["future"]["stored"] is None
    assert steps["today button"]["get"] == "2026-12-26" and steps["today button"]["todayHidden"] is True
    assert steps["bad stored value"]["get"] == "2026-12-26"
    assert [f["date"] for f in out["fired"]] == ["2025-06-30", "2026-12-26", "2024-03-31", "2026-12-26"]


def test_taxes_start_from_the_as_of_year_and_keep_a_pick_as_an_override():
    payload = json.loads((Path(__file__).parent / "fixtures" / "tax_year_payload.json").read_text(encoding="utf-8"))
    assert payload["years"] == [2025, 2026, 2027]
    runs = _node_json("tax_year_as_of.js", "tax-year.js", json.dumps(
        {"payload": payload, "dates": ["2025-06-30", "2024-01-01", "2027-02-01"]}))
    by = {run["asOf"]: run for run in runs}
    assert by["2025-06-30"]["urls"][-1] == "/api/tax-year/payload?year=2025"
    # Before every year offered: the first year offered.
    assert by["2024-01-01"]["urls"][-1] == "/api/tax-year/payload?year=2025"
    assert by["2027-02-01"]["urls"][-1] == "/api/tax-year/payload?year=2027"
    for run in runs:
        assert run["follow"] is False
    assert by["2025-06-30"]["followAfterPick"] is True
    assert by["2025-06-30"]["followAfterReset"] is False
    assert by["2025-06-30"]["lastUrl"] == "/api/tax-year/payload?year=2025"


# ------------------------------------------------------------ drill-downs --

def test_drill_drawer_is_one_shared_sheet_loaded_before_the_views():
    shell = _read("shell.html")
    assert shell.count('id="hub-drill"') == 1
    assert '<aside class="nf-drawer hub-drill" id="hub-drill" hidden role="dialog" aria-modal="true"' in shell
    assert 'id="hub-drill-close" aria-label="Close details"' in shell
    scripts = re.findall(r'src="/assets/([\w.-]+)"', shell)
    for view in ("tax-year.js", "retirement.js", "portfolio.js"):
        assert scripts.index("drill-drawer.js") < scripts.index(view), view
    js = _read("drill-drawer.js")
    # Read-only and local: the drawer draws what the tab already has.
    assert "fetch(" not in js and "innerHTML" in js and "esc(" in js


def test_each_tab_wires_its_figures_to_the_drill_drawer():
    shell = _read("shell.html")
    for key in ("value", "gain", "cost"):
        assert f'data-pf-drill="{key}"' in shell, key
    assert 'id="surplus-drill"' in shell
    assert "kind:'operating'" in _read("budget.js")
    assert "openHoldingsDrill(" in _read("portfolio.js")
    retirement = _read("retirement.js")
    assert "onClick:(_event, elements) => { if (elements.length) openYearDrill(" in retirement
    assert "data-rt-year" in retirement or "dataset.rtYear" in retirement
    assert "openRoomDrill(" in _read("tax-year.js")


def test_tax_room_drill_downs_add_up_to_the_figures():
    payload = json.loads((Path(__file__).parent / "fixtures" / "tax_year_payload.json").read_text())
    out = _node_json("tax_year_drill.js", "tax-year.js", json.dumps(payload))
    accounts = {account["kind"]: account for account in payload["accounts"]}
    assert out["kinds"] == ["rrsp", "tfsa", "fhsa"]
    assert len(out["opened"]) == 3
    for kind, drawer in zip(out["kinds"], out["opened"]):
        account = accounts[kind]
        counted = drawer["sections"][0]
        assert len(counted["rows"]) == len(account["flows"])
        contributed = counted["totals"][0]
        assert contributed[0] == "Contributed"
        money = lambda text: float(text.replace("$", "").replace(",", ""))
        assert money(contributed[-1]) == pytest.approx(account["contributed"])
        if account["withdrawn"]:
            assert money(counted["totals"][1][-1]) == pytest.approx(account["withdrawn"])
        room = drawer["sections"][1]
        assert money(room["totals"][0][-1]) == pytest.approx(account["left"])


# --------------------------------------------------------- motion polish --

def test_motion_settles_empty_states_bursts_and_stretches_list_ends():
    """motion.js: an empty state settles in only when rows give way to it (not
    on load, not from loading, not under reduced motion); the burst draws 12
    hidden dots and clears them; a list end stretches under 24px and springs
    back, but never when the page would scroll instead, mid-list, with Ctrl
    held, or under reduced motion."""
    out = _node_json("motion.js", "motion.js")
    assert out["rubber"][:3] == [0, 12, -12] and out["rubber"][3] <= 24
    assert out["swap"] == {"rowsToEmpty": True, "emptyToEmpty": False, "loadingToEmpty": False,
                           "rowsToRows": False, "firstDraw": False, "reducedRowsToEmpty": False}
    assert out["settleDuration"] == 160
    burst = out["burst"]
    assert (burst["dots"], burst["layers"], burst["hidden"]) == (12, 1, "true")
    assert (burst["left"], burst["startLeft"]) == ("115px", "100px")
    assert burst["cleared"] and burst["zeroSize"] == burst["none"] == burst["reduced"] == 0
    wheel = out["wheel"]
    assert all(-24 < v < 0 for v in wheel["pastEnd"]) and wheel["pastEnd"] == sorted(wheel["pastEnd"], reverse=True)
    assert wheel["stretching"] and wheel["cssVar"].endswith("px")
    assert wheel["afterRelease"] == {"stretching": False, "cssVar": None}
    assert 0 < wheel["pastTop"] < 24 and wheel["lines"] < 0
    for key in ("upAtBottom", "ctrl", "reduced", "midList", "pageScrolls", "notAList"):
        assert wheel[key] == 0, key
    assert wheel["pageScrollsButContained"] < 0


def test_motion_takes_its_colours_and_timings_from_the_tokens():
    js = _read("motion.js")
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgb\(|oklch\(", js)
    for name in ("--color-gain", "--color-accent", "--color-warn", "--dur-short", "--dur-burst", "--dur-long"):
        assert name in js
    assert "prefers-reduced-motion" in js
    assert "--dur-burst:" in _read("tokens.css")
    theme = _read("theme.css")
    for selector in (".nf-burst", ".nf-stretching > *", ".nf-stretch-release > *"):
        assert selector in theme
    assert re.search(r"\.combo-menu \{ overscroll-behavior: contain; \}", theme)
    shell = _read("shell.html")
    assert shell.index("/assets/motion.js") < shell.index("/assets/journal.js")


def test_journal_review_and_post_use_the_motion_effects():
    js = _read("journal.js")
    assert "motion.swap(wrap,reviewTableHtml())" in js
    assert "if(lastToReview>0&&toReview===0&&stats)motion.burst(" in js
    assert "motion.burst($('#toast'),'start')" in js
    assert "globalThis.NFMotion||" in js


def test_journal_step_bar_links_import_to_post_and_keeps_setup_apart():
    shell = _read("shell.html")
    nav = shell[shell.index('<nav class="jn-steps" id="tabs"'):]
    nav = nav[:nav.index("</nav>")]
    steps = re.findall(r'<li class="jn-step" data-step="(\w+)"><button type="button" data-tab="\1"', nav)
    assert steps == ["import", "transfers", "review", "close", "post"]
    # One linking line between each pair of steps, none after Post.
    assert nav.count('class="jn-step-link"') == 4
    setup = nav[nav.index('class="jn-steps-setup"'):]
    assert re.findall(r'data-tab="(\w+)"', setup) == ["rules", "accounts"]
    css = _read("journal.css")
    # The fill moves by transform only, and stops moving under reduced motion.
    fill = re.search(r"\.view-journal \.jn-step-fill \{([^}]*)\}", css).group(1)
    assert "transform: scaleX(0)" in fill and "transition: transform var(--dur-short)" in fill
    assert re.search(r"prefers-reduced-motion: reduce\) \{[^@]*\.jn-step-fill[^}]*transition: none", css)
    assert ".jn-step-btn[aria-current=\"step\"] .jn-step-mark" in css


def test_journal_step_bar_shows_what_waits_at_each_step():
    out = _node_json("journal_steps.js", "journal.js")
    # Ctrl+K lists each step by its label, not its note.
    assert [t["label"] for t in out["tabs"]] == ["Import", "Transfers", "Review", "Close", "Post", "Rules", "Accounts"]
    snaps = {s["at"]: s for s in out["snaps"]}

    def at(name):
        return {s["tab"]: s for s in snaps[name]["steps"]}

    first = at("import")
    assert first["import"]["current"] == "step" and not any(s["passed"] for s in first.values())
    assert (first["transfers"]["state"], first["transfers"]["note"]) == ("waiting", "1 pair suggested")
    assert (first["review"]["state"], first["review"]["note"]) == ("waiting", "2 to review")
    assert re.fullmatch(r"[A-Z][a-z]+ \d{4}", first["close"]["note"])
    # One categorized row plus one confirmed transfer pair.
    assert (first["post"]["state"], first["post"]["note"]) == ("waiting", "2 ready to post")
    assert [s["mark"] for s in first.values()] == ["1", "2", "3", "4", "5"]

    review = at("review")
    assert review["review"]["current"] == "step" and review["import"]["current"] is None
    assert [s["passed"] for s in review.values()] == [True, True, False, False, False]

    # Every row reviewed and no transfers left: those steps are clear, shown by
    # a check and said in words; the open step keeps its number.
    transfers = at("transfers")
    assert (transfers["review"]["state"], transfers["review"]["note"], transfers["review"]["mark"]) == ("clear", "All reviewed", "check")
    assert (transfers["transfers"]["state"], transfers["transfers"]["note"], transfers["transfers"]["mark"]) == ("clear", "None to match", "2")
    assert transfers["post"]["note"] == "4 ready to post"

    post = at("post")
    assert [s["passed"] for s in post.values()] == [True, True, True, True, False]
    assert post["transfers"]["mark"] == "check"

    rules = snaps["rules"]
    assert all(s["current"] is None and not s["passed"] for s in rules["steps"])
    assert rules["setup"] == ["page", None]


# ------------------------------------------------------- live field checks --

def test_field_check_rules_say_what_to_enter():
    """Amounts, dates, accounts, new account names and rule patterns are
    checked as they are typed; a message shows once the field is left and
    clears as soon as the entry is fixed."""
    out = _node_json("field_check.js", "field-check.js")
    rules = {name: dict((row[0], row[-1]) for row in rows) for name, rows in out["rules"].items() if name != "pattern"}
    assert rules["amount"] == {
        "": "Enter an amount.", "84.20": "", "1,234.5": "", "$12": "", ".5": "",
        "12..5": "Enter an amount like 84.20.", "abc": "Enter an amount like 84.20.",
        "84.205": "Use at most two decimal places.",
        "0": "Enter an amount more than 0.", "-3": "Enter an amount more than 0.",
    }
    assert rules["amountZero"] == {"0": "", "-0.01": "Enter an amount of 0 or more.", "": "Enter an amount."}
    assert rules["amountOptional"] == {"": "", "-250": "", "x": "Enter an amount like 84.20."}
    assert rules["parse"] == {"1,234.50": 1234.5, "$84.2": 84.2, "12..5": None, "": None, "-3": -3}
    # The clock is fixed at 2026-12-27: a year ahead is the last good day.
    assert rules["date"] == {
        "": "Pick a date.", "2026-12-27": "", "2027-12-27": "",
        "1899-12-31": "Pick a date from 1900 on.",
        "2027-12-28": "Pick a date no more than a year from today.",
        "20262-01-01": "Pick a date no more than a year from today.",
    }
    assert rules["account"] == {
        "": "Pick an account.", "Fod": "Pick an account from the list.", "Food": "",
        "same": "Pick a different account from the other side.", "category": "Pick a category.",
    }
    assert rules["name"] == {"": "Enter a name.", "cash": "That name is already an account or category.", "Savings": ""}
    patterns = {(p, t): message for p, t, message in out["rules"]["pattern"]}
    assert patterns[("", "contains")] == "Enter a pattern."
    assert patterns[("COSTCO (", "contains")] == ""
    assert patterns[("COSTCO (", "regex")].startswith("Check the pattern")
    assert patterns[("[abc", "regex")].startswith("Check the pattern")
    # Python-only spellings (inline flags, (?P<name>), \Z) are not flagged.
    assert patterns[("(?i)costco\\s+(?P<n>\\d+)\\Z", "regex")] == ""
    assert out["rules"]["toFix"] == ["1 entry to fix", "3 entries to fix"]

    steps = dict(out["steps"])
    assert steps["drawn"] == {"invalid": "false", "message": ""}
    assert steps["typing a slip"] == {"invalid": "false", "message": ""}  # quiet until the field is left
    assert steps["left"] == {"invalid": "true", "message": "Enter an amount like 84.20."}
    assert steps["fixed"] == {"invalid": "false", "message": ""}
    assert steps["cleared"] == {"invalid": "true", "message": "Enter an amount."}  # once left, it stays live
    assert out["bad"] == 2 and out["focusedFirst"] is True and out["secondInvalid"] == "true"


def test_manual_entry_checks_fields_live_and_writes_only_when_all_are_fixed():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node isn't installed")
    run = subprocess.run(
        [node, str(Path(__file__).parent / "js" / "journal_manual_checks.js"),
         str(_ASSETS / "field-check.js"), str(_ASSETS / "journal.js")],
        capture_output=True, text=True, timeout=30, check=True,
    )
    steps = {s["label"]: s for s in json.loads(run.stdout)}
    assert steps["opened"]["shown"] == {} and steps["opened"]["toFix"] == ""
    assert steps["typing an account"]["shown"] == {}
    assert steps["left the account"]["shown"] == {"debit": "Pick an account from the list."}
    assert steps["left the account"]["toFix"] == "1 entry to fix"
    assert steps["fixed the account"]["shown"] == {} and steps["fixed the account"]["toFix"] == ""
    assert steps["same account both sides"]["shown"] == {"credit": "Pick a different account from the other side."}
    pressed = steps["pressed write with problems"]
    assert pressed["shown"] == {"amount": "Enter an amount like 84.20.", "note": "Add a note."}
    assert pressed["toFix"] == "2 entries to fix" and pressed["calls"] == [] and pressed["focused"] == "0.amount"
    assert steps["all fixed"]["shown"] == {}
    written = steps["pressed write"]
    assert written["calls"] == ["/api/journal/manual"]
    line = written["body"]["lines"][0]
    assert {k: line[k] for k in ("debit", "credit", "amount", "note")} == {
        "debit": "Food", "credit": "Chequing", "amount": 1084.2, "note": "Market"}
    assert "checks" not in line


def test_journal_forms_check_before_they_save():
    js = _read("journal.js")
    # Every form that writes checks its fields first and stops on a problem.
    for button, event in (("#mn-write", "hold-check"), ("#mn-write", "hold-confirm"), ("#ru-add", "click"),
                          ("#ac-add", "click"), ("#close-calculate", "click")):
        start = js.index(f"$('{button}').addEventListener('{event}'")
        assert "FC().checkAll(watched)" in js[start:start + 200], (button, event)
    assert "if(FC().checkAll(watched))return;" in js  # a posted line's Save
    # Amounts are typed as text, so a slip like "12..5" can be named, not blanked.
    assert 'type="number" step="0.01"' not in js
    assert js.count('inputmode="decimal"') >= 4
    shell = _read("shell.html")
    assert shell.index('src="/assets/field-check.js"') < shell.index('src="/assets/journal.js"')
    css = _read("theme.css")
    assert ".nf-field-error" in css and "prefers-reduced-motion: reduce) { .nf-field-error { animation: none; }" in css


# ---------------------------------------------------------- hold to confirm --

def test_hold_to_confirm_needs_a_full_hold_or_two_separate_presses():
    """Holding for --dur-hold confirms once (the click after it is swallowed);
    releasing early or sliding off does nothing. One press arms the button
    ("Press again to ...", announced politely), a second press at least
    DOUBLE_MS later confirms, a double-click doesn't, and Escape, blur or the
    timeout put it back. Disabled buttons are left alone."""
    out = _node_json("hold_confirm.js", "hold-confirm.js")
    assert out["captureAll"] is True
    assert out["armed"] == {
        "text": "Press again to delete", "label": "Press again to delete: Delete scenario Plan A",
        "armed": True, "holding": False, "confirms": 0,
        "live": "Press again to delete. This can't be undone.", "stopped": True,
    }
    assert out["doubleClick"]["confirms"] == 0 and out["doubleClick"]["armed"] is True
    second = out["secondPress"]
    assert second["confirms"] == 1 and second["armed"] is False
    assert second["text"] == "Delete" and second["label"] == "Delete scenario Plan A"
    assert out["expired"]["armed"] is False and out["expired"]["label"] is None
    assert out["rearmed"]["armed"] is True and out["rearmed"]["confirms"] == 0
    assert out["escaped"]["armed"] is False and out["escaped"]["escapeHandled"] is True
    assert out["midHold"]["holding"] is True and out["midHold"]["confirms"] == 0
    assert out["held"]["confirms"] == 1 and out["held"]["armed"] is False and out["held"]["holding"] is False
    assert out["releasedEarly"]["confirms"] == 0 and out["releasedEarly"]["armed"] is False
    assert out["earlyThenClick"]["text"] == "Press again to write" and out["earlyThenClick"]["confirms"] == 0
    assert out["blurred"]["armed"] is False and out["blurred"]["text"] == "Write to workbook"
    assert out["slidOff"]["confirms"] == 0 and out["slidOff"]["holding"] is False
    assert out["disabled"]["confirms"] == 0 and out["disabled"]["armed"] is False and out["disabled"]["stopped"] is False
    assert out["enterRepeatBlocked"] is True
    refused = out["refused"]
    assert refused["checks"] == 2 and refused["armed"] is False and refused["holding"] is False and refused["confirms"] == 0
    assert out["fixedThenPress"]["armed"] is True and out["fixedThenPress"]["confirms"] == 0
    assert out["liveRegion"] == {"appended": True, "role": "status", "ariaLive": "polite", "className": "visually-hidden"}


def test_actions_that_cant_be_undone_use_hold_to_confirm_not_a_pop_up():
    shell = _read("shell.html")
    assert shell.index("/assets/hold-confirm.js") < shell.index("/assets/budget.js")
    budget, journal, scenarios = _read("budget.js"), _read("journal.js"), _read("scenarios.js")
    for js in (budget, journal, scenarios):
        assert "confirm(" not in js.replace("hold-confirm", "")
    holds = re.findall(r'<button[^>]*\bnf-hold\b[^>]*>', budget + journal + scenarios)
    assert len(holds) == 6
    for tag in holds:
        assert re.search(r'data-hold="(delete|write|post)"', tag), tag
        assert 'title="Hold to ' in tag, tag
    for marker in ("data-tx-delete", 'id="mn-write"', 'id="post-btn"', "ln-delete", "ru-delete", "data-delete-scenario"):
        assert any(marker in tag for tag in holds), marker
    assert "$('tx-body').addEventListener('hold-confirm'" in budget
    for wiring in ("$('#mn-write').addEventListener('hold-confirm'", "postBtn.addEventListener('hold-confirm'",
                   "$$('.ln-delete').forEach(btn=>btn.addEventListener('hold-confirm'",
                   "$$('.ru-delete').forEach(btn=>btn.addEventListener('hold-confirm'"):
        assert wiring in journal, wiring
    assert "document.addEventListener('hold-confirm'" in scenarios
    # The leave-the-tab guards keep the browser's prompt.
    assert "confirm('Discard unsaved budget changes?')" in _read("hub.js")


def test_hold_fill_uses_tokens_and_honours_reduced_motion():
    tokens, theme = _read("tokens.css"), _read("theme.css")
    assert re.search(r"--dur-hold:\s*800ms", tokens)
    rules = theme[theme.index(".nf-hold {"):]
    assert "transition: transform var(--dur-hold) linear" in rules
    assert "@media (prefers-reduced-motion: reduce)" in rules
    assert not re.search(r"\b(?:rgba?|hsla?|oklch)\(|#[0-9a-fA-F]{3,8}\b", rules.split("/* Fields */")[0])
