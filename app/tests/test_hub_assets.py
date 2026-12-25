"""Tests for the finance-hub static asset bundle: the shell HTML plus the
per-view CSS/JS that used to live in three separate Python HTML-template
modules — budget_dashboard/html.py, portfolio_tracker/io_html.py, and
journal_entry/html.py — all deleted now that the hub serves one page with
six tabs (Report, Budget, Portfolio, Retirement, Taxes, Journal) instead of
three standalone dashboards.
"""
from __future__ import annotations

import re
from pathlib import Path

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
    assert "'noface.taxYear'" in js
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
    assert "$('asset-total').textContent=BALANCE_CAD.format" in js
    assert "$('liability-total').textContent=BALANCE_CAD.format" in js
    assert "<strong>${BALANCE_CAD.format(item.balance||0)}</strong>" in js
    assert "const money = v => CAD.format(v||0);" in js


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
            rf'class="nf-stat-label">{label}</span><span class="nf-stat-value" id="{element_id}"', stats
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
    assert "age.textContent = ageLabel(row);" in js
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
        "/api/transactions/categorize", "/api/transactions/status",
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
