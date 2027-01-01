"""Local HTTP server for the finance hub: serves the shell UI and every
Budget / Portfolio / Retirement / Taxes / Journal API route from one process.

Thin by design, following the pattern proven in journal_entry's original
server.py: every decision lives in the app objects (JournalApp,
BudgetPayloadCache, PortfolioRefreshJob); this module only translates
HTTP <-> Python calls and turns exceptions into JSON error responses. Binds
to 127.0.0.1 only — this is a single-user local tool, not a network service.
"""
from __future__ import annotations

import json
import os
import threading
import webbrowser
from datetime import date
from typing import Any
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from journal_entry.app import JournalApp, RowConflictError
from journal_entry.csv_import import CsvFormatError
from journal_entry.xlsx_append import UnknownAccountError, VerificationError, WorkbookLockedError

from .budget_api import BudgetPayloadCache
from .budget_link import (
    PlanEvaluator,
    ScenarioStore,
    compare_scenarios,
    resolve_request,
    validate_budget_changes,
)
from .budget_plan_api import BudgetPlanSourceCache, read_budget_plan, write_budget_plan
from .idle_monitor import IdleMonitor, start_idle_watcher
from .portfolio_api import (
    PortfolioRefreshJob,
    list_price_overrides,
    preview_portfolio_import,
    read_cache,
    save_portfolio_import,
    save_price_overrides,
    stale_days,
)
from .retirement import build_retirement_defaults, forecast_retirement
from .settings import app_version, describe_files
from .tax_year_api import TaxYearInputsStore, TaxYearService, read_portfolio_rows

_ASSET_DIR = Path(__file__).parent / "assets"
# Budget and Journal both replace the same ZIP package. Serialize the whole
# read/backup/write/verify operation across routes and browser tabs.
_WORKBOOK_WRITE_LOCK = threading.RLock()
_ASSET_MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".woff2": "font/woff2",
    ".txt": "text/plain; charset=utf-8",
}
# Explicit allowlist: static assets never take an arbitrary filename from the
# URL, so there's no path-traversal surface to worry about.
_ASSETS = {
    "shell.html",
    "theme.css", "tokens.css", "base.css", "hub.js", "settings.js", "combobox.js", "command-bar.js",
    "as-of.js", "drill-drawer.js", "motion.js", "hold-confirm.js", "field-check.js",
    "budget.css", "budget.js",
    "budget-plan.css", "budget-plan.js",
    "retirement.css", "retirement.js", "scenarios.js",
    "tax-year.css", "tax-year.js",
    "portfolio.css", "portfolio.js",
    "journal.css", "journal.js",
    "chart.umd.min.js", "chart-theme.js", "OFL.txt",
    "plex-sans-400.woff2", "plex-sans-500.woff2", "plex-sans-600.woff2",
    "plex-mono-400.woff2",
}

_ERROR_STATUS: dict[type[Exception], HTTPStatus] = {
    KeyError: HTTPStatus.BAD_REQUEST,
    ValueError: HTTPStatus.BAD_REQUEST,
    FileNotFoundError: HTTPStatus.BAD_REQUEST,
    CsvFormatError: HTTPStatus.BAD_REQUEST,
    UnknownAccountError: HTTPStatus.BAD_REQUEST,
    WorkbookLockedError: HTTPStatus.CONFLICT,
    RowConflictError: HTTPStatus.CONFLICT,
    VerificationError: HTTPStatus.INTERNAL_SERVER_ERROR,
}


# Only the hub's own page may call the API. A Host check stops DNS rebinding
# (another site's name pointed at 127.0.0.1), and an Origin check on writes
# stops a page on another site from POSTing to the hub in the background.
_LOCAL_HOSTNAMES = {"127.0.0.1", "localhost", "[::1]"}


def _hostname(host_header: str) -> str:
    host = host_header.strip().lower()
    if host.startswith("["):
        return host.split("]", 1)[0] + "]"
    return host.rsplit(":", 1)[0] if ":" in host else host


def is_local_request(headers: Any, *, write: bool) -> bool:
    """True when the request comes from the hub's own page on this machine."""
    host = headers.get("Host")
    if not host or _hostname(host) not in _LOCAL_HOSTNAMES:
        return False
    origin = headers.get("Origin")
    if write and origin is not None:
        parts = urlsplit(origin)
        if parts.scheme != "http" or parts.netloc.lower() != host.strip().lower():
            return False
    return True


def _status_for(exc: Exception) -> HTTPStatus:
    for exc_type, status in _ERROR_STATUS.items():
        if isinstance(exc, exc_type):
            return status
    return HTTPStatus.INTERNAL_SERVER_ERROR


def _parse_date(value: str | None) -> date:
    if not value:
        raise ValueError("posting_date is required")
    return date.fromisoformat(value)


def _parse_as_of(value: str | None) -> date | None:
    """The top bar's "as of" date (YYYY-MM-DD); empty means the newest data."""
    if value in (None, ""):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError("as_of must be a date like 2026-12-31") from None


def _parse_year(value: str | None) -> int | None:
    if value in (None, ""):
        return None
    if not value.isdigit() or len(value) != 4:
        raise ValueError("year must be four digits")
    return int(value)


def make_handler(
    journal_app: JournalApp,
    budget_cache: BudgetPayloadCache,
    portfolio_job: PortfolioRefreshJob,
    portfolio_payload_path: str | Path,
    idle_monitor: IdleMonitor,
    workbook_path: str | Path,
    *,
    budget_plan_cache: BudgetPlanSourceCache | None = None,
    scenarios_path: str | Path | None = None,
    plan_evaluator: PlanEvaluator | None = None,
    updater: Any = None,
    data_settings: Any = None,
    db_path: str | Path | None = None,
    tax_year_path: str | Path | None = None,
) -> type[BaseHTTPRequestHandler]:
    """Build a request-handler class closing over the hub's app objects.

    `updater` is the installed app's finance_hub.updates.UpdateService; without
    one (a dev run) /api/update reports updates as disabled. `data_settings` is
    the installed app's finance_hub.settings.DataFolderService; without one the
    Settings panel shows the data paths read-only.
    """

    payload_path = Path(portfolio_payload_path)
    budget_workbook_path = Path(workbook_path)
    plan_cache = budget_plan_cache if budget_plan_cache is not None else BudgetPlanSourceCache(budget_workbook_path)
    scenario_store = ScenarioStore(
        scenarios_path if scenarios_path is not None
        else payload_path.with_name("budget_scenarios.json")
    )
    evaluator = plan_evaluator if plan_evaluator is not None else PlanEvaluator()
    tax_year_service = TaxYearService(
        TaxYearInputsStore(
            tax_year_path if tax_year_path is not None
            else payload_path.with_name("tax_year.json")
        ),
        portfolio_rows=lambda: read_portfolio_rows(Path(portfolio_job.workbook_path).parent),
    )

    class Handler(BaseHTTPRequestHandler):
        server_version = "FinanceHub/1"

        def log_message(self, format: str, *args: object) -> None:
            pass  # keep the console quiet; failures still come back as JSON

        def _send_json(self, payload: object, status: HTTPStatus = HTTPStatus.OK) -> None:
            body = json.dumps(payload, default=str).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_bytes(self, body: bytes, content_type: str) -> None:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_asset(self, name: str) -> None:
            if name not in _ASSETS:
                self._send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)
                return
            asset_path = _ASSET_DIR / name
            self._send_bytes(asset_path.read_bytes(), _ASSET_MIME[asset_path.suffix])

        def _read_json(self) -> dict:
            length = int(self.headers.get("Content-Length", 0) or 0)
            if not length:
                return {}
            return json.loads(self.rfile.read(length))

        def _handle(self, fn) -> None:
            try:
                result = fn()
                self._send_json(result if result is not None else {"ok": True})
            except Exception as exc:  # noqa: BLE001 - convert every failure to JSON
                self._send_json({"error": str(exc)}, _status_for(exc))

        # ------------------------------------------------------- portfolio --
        def _portfolio_payload(self) -> dict:
            cached = read_cache(payload_path)
            if cached is None:
                return {"payload": None, "generated_at": None, "stale_days": None}
            return {
                "payload": cached.get("payload"),
                "generated_at": cached.get("generated_at"),
                "stale_days": stale_days(cached.get("generated_at")),
            }

        def _portfolio_refresh(self) -> dict:
            portfolio_job.start()
            return {"state": "running"}

        def _save_price_overrides(self, body: dict) -> dict:
            # The pipeline rewrites the same workbook's Report_* sheets.
            if portfolio_job.status()["state"] == "running":
                raise RuntimeError("A portfolio refresh is running - save again when it finishes")
            return save_price_overrides(portfolio_job.workbook_path, body.get("overrides"))

        def _heartbeat(self) -> dict:
            idle_monitor.beat()
            return {"ok": True}

        # --------------------------------------------------------- updates --
        def _update_status(self) -> dict:
            return updater.status() if updater is not None else {"enabled": False}

        def _update_check(self) -> dict:
            if updater is None:
                return {"enabled": False}
            return updater.check_now()

        def _update_restart(self) -> dict:
            if updater is None:
                raise ValueError("Updates are only available in the installed app")
            if portfolio_job.status()["state"] == "running":
                raise RuntimeError("A portfolio refresh is running - restart when it finishes")
            # Hold the workbook lock so no Budget or Journal write is cut off.
            with _WORKBOOK_WRITE_LOCK:
                return updater.request_restart(self.server.shutdown)

        # -------------------------------------------------------- settings --
        def _settings(self) -> dict:
            files = [
                ("Budget workbook", budget_workbook_path),
                ("Portfolio workbook", Path(portfolio_job.workbook_path)),
                ("Portfolio cache", payload_path),
            ]
            if db_path is not None:
                files.insert(2, ("Journal database", Path(db_path)))
            data: dict[str, Any] = {
                "folder": str(budget_workbook_path.parent),
                "files": describe_files(files),
            }
            if data_settings is not None:
                data.update(data_settings.status())
            else:
                data.update({
                    "editable": False,
                    "locked_reason": (
                        "Set by the NOFACE_HOME environment variable."
                        if os.environ.get("NOFACE_HOME")
                        else "Set on the command line when the hub started."
                    ),
                })
            return {"version": app_version(updater), "data": data}

        def _require_data_settings(self) -> Any:
            if data_settings is None:
                raise ValueError("The data folder can only be changed in the installed app")
            return data_settings

        def _settings_restart(self) -> dict:
            service = self._require_data_settings()
            if portfolio_job.status()["state"] == "running":
                raise RuntimeError("A portfolio refresh is running - restart when it finishes")
            # Hold the workbook lock so no Budget or Journal write is cut off.
            with _WORKBOOK_WRITE_LOCK:
                return service.request_restart(self.server.shutdown)

        def _month_close_portfolio(self) -> dict | None:
            cached = read_cache(payload_path)
            payload = cached.get("payload") if cached else None
            if not payload:
                return None
            return {
                "total_value_cad": payload.get("total_value_cad"),
                "as_of_date": payload.get("as_of_date"),
                "generated_at": cached.get("generated_at"),
            }

        def _month_close_preview(self, body: dict) -> dict:
            selection = {
                "investment": body.get("investment", {}),
                "transit": body.get("transit", {}),
            }
            return journal_app.month_close_preview(
                body["month"], self._month_close_portfolio(), selection
            )

        def _month_close_stage(self, body: dict) -> dict:
            selection = {
                "investment": body.get("investment", {}),
                "transit": body.get("transit", {}),
            }
            return journal_app.stage_month_close(
                body["month"], self._month_close_portfolio(), selection
            )

        # ---------------------------------------------------- budget plan --
        def _budget_plan_payload(self, year_param: str | None) -> dict:
            if not year_param:
                raise ValueError("year is required")
            year = int(year_param)
            if not 1900 <= year <= 9999:
                raise ValueError("year must be between 1900 and 9999")
            return read_budget_plan(budget_workbook_path, year, cache=plan_cache)

        def _budget_plan_save(self, body: dict) -> None:
            if not isinstance(body, dict) or not isinstance(body.get("updates"), list):
                raise ValueError("updates must be a list")
            updates = []
            for item in body["updates"]:
                if not isinstance(item, dict) or not {"category", "month", "value"} <= item.keys():
                    raise ValueError("Each update requires category, month, and value")
                updates.append((item["category"], item["month"], item["value"]))
            with _WORKBOOK_WRITE_LOCK:
                write_budget_plan(budget_workbook_path, updates)
                budget_cache.invalidate()
                plan_cache.invalidate()

        # ------------------------------------------------------ retirement --
        def _retirement_defaults(self, as_of: date | None = None) -> dict:
            cached = read_cache(payload_path)
            return build_retirement_defaults(
                budget_cache.get(),
                cached,
                portfolio_stale_days=stale_days(
                    cached.get("generated_at") if cached else None
                ),
                as_of=as_of,
            )

        def _forecast_start(self) -> date:
            cached = read_cache(payload_path)
            portfolio_payload = cached.get("payload") if cached else None
            raw_start = portfolio_payload.get("as_of_date") if portfolio_payload else None
            return date.fromisoformat(raw_start) if raw_start else date.today()

        def _retirement_forecast(self, body: dict) -> dict:
            return forecast_retirement(body, start_date=self._forecast_start())

        # ------------------------------------------------ budget scenarios --
        def _budget_impact(self, body: dict) -> dict:
            inputs, target = resolve_request(body, self._retirement_defaults)
            carry = body.get("carry_into_retirement", True)
            if not isinstance(carry, bool):
                raise ValueError("carry_into_retirement must be true or false")
            include_ready = body.get("include_ready", True)
            if not isinstance(include_ready, bool):
                raise ValueError("include_ready must be true or false")
            return evaluator.impact(
                inputs, validate_budget_changes(body.get("budget_changes")),
                start_date=self._forecast_start(),
                carry_into_retirement=carry, target_success=target,
                include_ready=include_ready,
            )

        def _compare_scenarios(self, body: dict) -> dict:
            inputs, target = resolve_request(body, self._retirement_defaults)
            return compare_scenarios(
                evaluator, inputs, scenario_store.list(),
                start_date=self._forecast_start(), target_success=target,
            )

        def _delete_scenario(self, name: str) -> dict:
            if not scenario_store.delete(name):
                raise KeyError(f"No scenario named {name}")
            return {"deleted": name}

        # ------------------------------------------------------------ POST --
        def _post(self, body: dict) -> dict:
            with _WORKBOOK_WRITE_LOCK:
                result = journal_app.post(_parse_date(body["posting_date"]))
                budget_cache.invalidate()  # the Journal sheet just changed
                plan_cache.invalidate()
            return result

        def _post_manual(self, body: dict) -> dict:
            if not isinstance(body.get("lines"), list) or not all(
                isinstance(line, dict) for line in body["lines"]
            ):
                raise ValueError("lines must be a list of objects")
            lines = [
                {**line, "posting_date": _parse_date(line.get("posting_date"))}
                for line in body["lines"]
            ]
            with _WORKBOOK_WRITE_LOCK:
                result = journal_app.post_manual(lines)
                budget_cache.invalidate()  # the Journal sheet just changed
                plan_cache.invalidate()
            return result

        def _update_journal_row(self, body: dict) -> dict:
            with _WORKBOOK_WRITE_LOCK:
                result = journal_app.update_journal_row(
                    body["row_number"], posting_date=_parse_date(body["posting_date"]),
                    debit=body["debit"], credit=body["credit"], amount=body["amount"],
                    note=body.get("note", ""), expected=body["expected"],
                    # The Budget drill-down edits any Journal row, including
                    # ones typed directly in Excel; the Journal tab keeps the
                    # posted-batches-only guard.
                    require_posted=not body.get("any_row", False),
                )
                budget_cache.invalidate()  # the Journal sheet just changed
                plan_cache.invalidate()
            return result

        def _add_account(self, body: dict) -> dict:
            with _WORKBOOK_WRITE_LOCK:
                result = journal_app.add_account(
                    body.get("name"), body.get("kind"), body.get("opening_balance", 0)
                )
                budget_cache.invalidate()  # Ledger and profile accounts just changed
                plan_cache.invalidate()
            return result

        # ------------------------------------------------------------ GET --
        def _refuse_foreign(self, *, write: bool) -> bool:
            if is_local_request(self.headers, write=write):
                return False
            self._send_json({"error": "forbidden"}, HTTPStatus.FORBIDDEN)
            return True

        def do_GET(self) -> None:  # noqa: N802
            if self._refuse_foreign(write=False):
                return
            parts = urlsplit(self.path)
            path, query = parts.path, parse_qs(parts.query)
            if path == "/":
                self._send_asset("shell.html")
            elif path.startswith("/assets/"):
                self._send_asset(path[len("/assets/"):])
            elif path == "/api/update":
                self._handle(self._update_status)
            elif path == "/api/settings":
                self._handle(self._settings)
            elif path == "/api/budget/payload":
                self._handle(budget_cache.get)
            elif path == "/api/budget-plan/payload":
                self._handle(lambda: self._budget_plan_payload(query.get("year", [None])[0]))
            elif path == "/api/budget/transactions":
                self._handle(lambda: budget_cache.query_transactions(
                    start=query.get("start", [None])[0],
                    end=query.get("end", [None])[0],
                    category=query.get("category", [None])[0],
                    account=query.get("account", [None])[0],
                    kind=query.get("kind", [None])[0],
                    q=query.get("q", [None])[0],
                    limit=int(query.get("limit", [100])[0]),
                    offset=int(query.get("offset", [0])[0]),
                ))
            elif path == "/api/portfolio/payload":
                self._handle(self._portfolio_payload)
            elif path == "/api/portfolio/status":
                self._handle(portfolio_job.status)
            elif path == "/api/portfolio/price-overrides":
                self._handle(lambda: list_price_overrides(portfolio_job.workbook_path))
            elif path == "/api/scenarios":
                self._handle(lambda: {"scenarios": scenario_store.list()})
            elif path == "/api/tax-year/payload":
                self._handle(lambda: tax_year_service.payload(
                    _parse_year(query.get("year", [None])[0])
                ))
            elif path == "/api/retirement/defaults":
                self._handle(lambda: self._retirement_defaults(
                    _parse_as_of(query.get("as_of", [None])[0])
                ))
            elif path == "/api/journal/row":
                self._handle(lambda: journal_app.journal_row(int(query.get("row", [""])[0])))
            elif path == "/api/accounts":
                self._handle(journal_app.accounts)
            elif path == "/api/transactions":
                statuses = query.get("status")
                statuses = statuses[0].split(",") if statuses else None
                account = query.get("account", [None])[0]
                self._handle(lambda: journal_app.list_transactions(status=statuses, account=account))
            elif path == "/api/rules":
                self._handle(journal_app.rules)
            elif path == "/api/transfers/suggested":
                self._handle(journal_app.suggested_transfers)
            elif path == "/api/month-close":
                self._handle(lambda: journal_app.month_close_preview(
                    query.get("month", [None])[0], self._month_close_portfolio()
                ))
            elif path == "/api/post/preview":
                self._handle(lambda: journal_app.post_preview(_parse_date(query.get("posting_date", [None])[0])))
            elif path == "/api/batches":
                self._handle(journal_app.batches)
            elif path.startswith("/api/batches/") and path.endswith("/lines"):
                batch_id = path[len("/api/batches/"):-len("/lines")]
                self._handle(lambda: journal_app.batch_lines(batch_id))
            else:
                self._send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)

        # ----------------------------------------------------------- POST --
        def do_POST(self) -> None:  # noqa: N802
            if self._refuse_foreign(write=True):
                return
            path = urlsplit(self.path).path
            try:
                body = self._read_json()
            except (ValueError, UnicodeDecodeError) as exc:
                self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return
            if path == "/api/heartbeat":
                self._handle(self._heartbeat)
            elif path == "/api/update/check":
                self._handle(self._update_check)
            elif path == "/api/update/restart":
                self._handle(self._update_restart)
            elif path == "/api/settings/data-folder/check":
                self._handle(lambda: self._require_data_settings().check(body.get("folder")))
            elif path == "/api/settings/data-folder/browse":
                self._handle(lambda: self._require_data_settings().browse())
            elif path == "/api/settings/data-folder":
                self._handle(lambda: self._require_data_settings().save(
                    body.get("folder"), use_examples=body.get("use_examples") is True,
                ))
            elif path == "/api/settings/restart":
                self._handle(self._settings_restart)
            elif path == "/api/portfolio/refresh":
                self._handle(self._portfolio_refresh)
            elif path == "/api/portfolio/price-overrides":
                self._handle(lambda: self._save_price_overrides(body))
            elif path == "/api/portfolio/import/preview":
                self._handle(lambda: preview_portfolio_import(
                    body["text"], portfolio_job.workbook_path.parent,
                ))
            elif path == "/api/portfolio/import":
                self._handle(lambda: save_portfolio_import(
                    body["text"], portfolio_job.workbook_path.parent,
                ))
            elif path == "/api/tax-year/inputs":
                self._handle(lambda: tax_year_service.save_inputs(body))
            elif path == "/api/retirement/forecast":
                self._handle(lambda: self._retirement_forecast(body))
            elif path == "/api/budget-plan/save":
                self._handle(lambda: self._budget_plan_save(body))
            elif path == "/api/budget-link/impact":
                self._handle(lambda: self._budget_impact(body))
            elif path == "/api/scenarios":
                self._handle(lambda: scenario_store.save(body))
            elif path == "/api/scenarios/compare":
                self._handle(lambda: self._compare_scenarios(body))
            elif path == "/api/import/sniff":
                self._handle(lambda: journal_app.sniff(body["text"], body.get("filename")))
            elif path == "/api/import/mapping":
                self._handle(lambda: journal_app.save_mapping(
                    body["header_signature"], body["label"], body["default_account"],
                    body["mapping"], body["date_format"],
                    headers=body.get("headers"), filename=body.get("filename"),
                ))
            elif path == "/api/import/preview-dates":
                self._handle(lambda: journal_app.preview_dates(
                    body["text"], body["date_col"], body["date_format"],
                ))
            elif path == "/api/import/commit":
                self._handle(lambda: journal_app.import_csv(
                    body["text"], header_signature=body.get("header_signature"),
                    account=body.get("account"), mapping=body.get("mapping"),
                    date_format=body.get("date_format"),
                ))
            elif path == "/api/import/undo":
                self._handle(lambda: journal_app.undo_import(body["fingerprints"]))
            elif path == "/api/transactions/categorize":
                self._handle(lambda: journal_app.categorize(
                    body["fingerprints"], body["category"], body.get("note", ""),
                    learn=body.get("learn", True),
                ))
            elif path == "/api/transactions/accept-suggestions":
                self._handle(lambda: journal_app.accept_suggestions(
                    float(body["min_confidence"]), body.get("fingerprints"),
                ))
            elif path == "/api/transactions/candidates":
                self._handle(lambda: journal_app.candidates(
                    body["fingerprint"], int(body.get("limit", 9)),
                ))
            elif path == "/api/transactions/resuggest":
                self._handle(journal_app.refresh_suggestions)
            elif path == "/api/transactions/status":
                self._handle(lambda: journal_app.set_status(body["fingerprints"], body["status"]))
            elif path == "/api/rules":
                self._handle(lambda: journal_app.add_rule(
                    body["pattern"], body["category"], body.get("note", ""),
                    match_type=body.get("match_type", "contains"),
                ))
            elif path == "/api/transfers/confirm":
                self._handle(lambda: journal_app.confirm_transfer(
                    body["outgoing_fingerprint"], body["incoming_fingerprint"], body.get("note", ""),
                ))
            elif path == "/api/transfers/unlink":
                self._handle(lambda: journal_app.unlink_transfer(body["fingerprint"]))
            elif path == "/api/month-close/preview":
                self._handle(lambda: self._month_close_preview(body))
            elif path == "/api/month-close/stage":
                self._handle(lambda: self._month_close_stage(body))
            elif path == "/api/month-close/remove":
                self._handle(lambda: journal_app.remove_month_close(
                    body["month"], self._month_close_portfolio(), body["kind"]
                ))
            elif path == "/api/post":
                self._handle(lambda: self._post(body))
            elif path == "/api/journal/row":
                self._handle(lambda: self._update_journal_row(body))
            elif path == "/api/journal/manual":
                self._handle(lambda: self._post_manual(body))
            elif path == "/api/accounts":
                self._handle(lambda: self._add_account(body))
            else:
                self._send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)

        # --------------------------------------------------------- DELETE --
        def do_DELETE(self) -> None:  # noqa: N802
            if self._refuse_foreign(write=True):
                return
            path = urlsplit(self.path).path
            if path.startswith("/api/rules/"):
                rule_id = int(path.rsplit("/", 1)[-1])
                self._handle(lambda: journal_app.delete_rule(rule_id))
            elif path.startswith("/api/scenarios/"):
                name = unquote(path[len("/api/scenarios/"):])
                self._handle(lambda: self._delete_scenario(name))
            else:
                self._send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)

    return Handler


_IDLE_TIMEOUT_SECONDS = 60.0
_IDLE_CHECK_INTERVAL_SECONDS = 5.0


def run(
    workbook_path: str | Path,
    db_path: str | Path,
    *,
    portfolio_workbook: str | Path,
    portfolio_payload: str | Path,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
    scenarios_path: str | Path | None = None,
    updater: Any = None,
    data_settings: Any = None,
) -> None:
    journal_app = JournalApp.create(workbook_path, db_path)
    budget_cache = BudgetPayloadCache(workbook_path)
    portfolio_job = PortfolioRefreshJob(portfolio_workbook, portfolio_payload)
    idle_monitor = IdleMonitor(timeout_seconds=_IDLE_TIMEOUT_SECONDS)
    handler = make_handler(
        journal_app, budget_cache, portfolio_job, portfolio_payload, idle_monitor, workbook_path,
        scenarios_path=scenarios_path, updater=updater,
        data_settings=data_settings, db_path=db_path,
    )
    server = ThreadingHTTPServer((host, port), handler)
    url = f"http://{host}:{port}/"
    print(f"Finance hub running at {url}")
    print("Press Ctrl+C to stop.")
    stop_watching = start_idle_watcher(
        server, idle_monitor, check_interval_seconds=_IDLE_CHECK_INTERVAL_SECONDS
    )
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_watching.set()
        server.server_close()
        journal_app.close()
