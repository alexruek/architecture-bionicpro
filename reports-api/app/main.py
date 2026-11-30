"""reports-api: отчеты о работе протезов из витрины ClickHouse.

Запросы приходят только через bionicpro-auth с access_token пользователя.
Пользователь получает отчет только о своих протезах: логин берется из
проверенного токена, а не из параметров запроса.
"""

import logging
from datetime import date

from fastapi import FastAPI, Header, Query
from fastapi.responses import JSONResponse

from .auth import AuthError, KeysUnavailable, TokenVerifier
from .config import Settings, load_settings
from .report import PeriodError, build_report, resolve_period
from .repository import ClickHouseReports, StorageUnavailable

logger = logging.getLogger("reports-api")

NO_STORE = {"Cache-Control": "no-store"}


def _error(status_code: int, detail: str, headers: dict | None = None, **extra) -> JSONResponse:
    return JSONResponse({"detail": detail, **extra}, status_code=status_code, headers={**NO_STORE, **(headers or {})})


def _parse_date(value: str | None) -> date | None:
    # Даты разбираются после проверки токена: неаутентифицированный запрос всегда получает 401.
    return date.fromisoformat(value) if value else None


def create_app(settings: Settings | None = None, verifier=None, repository=None) -> FastAPI:
    settings = settings or load_settings()
    verifier = verifier or TokenVerifier(settings)
    repository = repository or ClickHouseReports(
        settings.clickhouse_url, settings.clickhouse_user, settings.clickhouse_password,
        settings.clickhouse_database,
    )

    app = FastAPI(title="reports-api", docs_url=None, redoc_url=None)

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.get("/reports")
    def get_report(
        authorization: str | None = Header(default=None),
        date_from: str | None = Query(default=None, alias="from"),
        date_to: str | None = Query(default=None, alias="to"),
        username: str | None = Query(default=None),
    ):
        try:
            principal = verifier.verify(authorization)
        except AuthError as exc:
            logger.info("rejected request: %s", exc)
            return _error(401, "not authenticated", {"WWW-Authenticate": 'Bearer error="invalid_token"'})
        except KeysUnavailable as exc:
            logger.warning("signing keys are unavailable: %s", exc)
            return _error(503, "identity provider is unavailable")
        if settings.required_role not in principal.roles:
            return _error(403, "report is available only to prosthesis users")
        # Параметр username допускается только для явного указания себя.
        if username is not None and username != principal.username:
            logger.warning("user %s requested report of %s", principal.username, username)
            return _error(403, "access to other users' reports is denied")
        try:
            requested_from, requested_to = _parse_date(date_from), _parse_date(date_to)
        except ValueError:
            return _error(422, "dates must be in YYYY-MM-DD format")
        try:
            period = resolve_period(requested_from, requested_to, repository.processed_period(),
                                    settings.default_period_days, settings.max_period_days)
            rows = repository.daily_rows(principal.username, period.date_from, period.date_to)
        except PeriodError as exc:
            extra = {}
            if exc.processed is not None:
                extra["processed_period"] = {
                    "from": exc.processed.first_day.isoformat() if exc.processed.first_day else None,
                    "to": exc.processed.last_day.isoformat() if exc.processed.last_day else None,
                }
            return _error(exc.status_code, exc.detail, **extra)
        except StorageUnavailable as exc:
            logger.error("clickhouse is unavailable: %s", exc)
            return _error(503, "report storage is unavailable")
        report = build_report(principal.username, rows, period, settings.slow_response_ms)
        logger.info("report for %s: %s..%s, %d rows", principal.username, period.date_from, period.date_to, len(rows))
        return JSONResponse(report, headers=NO_STORE)

    return app


def build() -> FastAPI:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    return create_app()
