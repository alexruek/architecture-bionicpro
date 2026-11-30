"""reports-api: отчеты о работе протезов из витрины ClickHouse.

Запросы приходят только через bionicpro-auth с access_token пользователя.
Пользователь получает отчет только о своих протезах: логин берется из
проверенного токена, а не из параметров запроса.

Готовый отчет хранится в S3 и раздается через CDN. Ответ /reports содержит
подписанную ссылку на отчет. Витрина читается, только если отчета для текущей
версии данных в S3 еще нет.
"""

import json
import logging
from datetime import date

from fastapi import FastAPI, Header, Query
from fastapi.responses import JSONResponse

from .auth import AuthError, KeysUnavailable, TokenVerifier
from .cdn import LinkSigner
from .config import Settings, load_settings
from .report import PeriodError, build_report, resolve_period
from .repository import CachedMartState, ClickHouseReports, StorageUnavailable
from .storage import ObjectStorageUnavailable, S3Reports, report_key

logger = logging.getLogger("reports-api")

NO_STORE = {"Cache-Control": "no-store"}


def _error(status_code: int, detail: str, headers: dict | None = None, **extra) -> JSONResponse:
    return JSONResponse({"detail": detail, **extra}, status_code=status_code, headers={**NO_STORE, **(headers or {})})


def _parse_date(value: str | None) -> date | None:
    # Даты разбираются после проверки токена: неаутентифицированный запрос всегда получает 401.
    return date.fromisoformat(value) if value else None


def _period(first: date | None, last: date | None) -> dict:
    return {"from": first.isoformat() if first else None, "to": last.isoformat() if last else None}


def create_app(settings: Settings | None = None, verifier=None, repository=None, storage=None,
               signer: LinkSigner | None = None, mart_state: CachedMartState | None = None) -> FastAPI:
    settings = settings or load_settings()
    verifier = verifier or TokenVerifier(settings)
    repository = repository or ClickHouseReports(
        settings.clickhouse_url, settings.clickhouse_user, settings.clickhouse_password,
        settings.clickhouse_database,
    )
    storage = storage or S3Reports(settings.s3_endpoint_url, settings.s3_access_key, settings.s3_secret_key,
                                   settings.s3_bucket)
    signer = signer or LinkSigner(settings.cdn_public_url, settings.cdn_link_secret, settings.cdn_link_ttl_seconds)
    mart_state = mart_state or CachedMartState(repository, settings.mart_state_ttl_seconds)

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
            state = mart_state.get()
            period = resolve_period(requested_from, requested_to, state.processed,
                                    settings.default_period_days, settings.max_period_days)
            key = report_key(settings.cdn_link_secret, principal.username, state.version,
                             period.requested_from, period.requested_to)
            cached = storage.exists(key)
            if not cached:
                # Отчета для этой версии данных еще нет: единственное место, где читается витрина.
                rows = repository.daily_rows(principal.username, period.date_from, period.date_to)
                report = build_report(principal.username, rows, period, settings.slow_response_ms)
                storage.put(key, json.dumps(report, ensure_ascii=False, separators=(",", ":")).encode())
        except PeriodError as exc:
            extra = {}
            if exc.processed is not None:
                extra["processed_period"] = _period(exc.processed.first_day, exc.processed.last_day)
            return _error(exc.status_code, exc.detail, **extra)
        except StorageUnavailable as exc:
            logger.error("clickhouse is unavailable: %s", exc)
            return _error(503, "report database is unavailable")
        except ObjectStorageUnavailable as exc:
            logger.error("object storage is unavailable: %s", exc)
            return _error(503, "object storage is unavailable")
        link = signer.sign(key)
        logger.info("report for %s: %s..%s, data version %s, %s", principal.username, period.date_from,
                    period.date_to, state.version, "found in storage" if cached else "generated")
        return JSONResponse({
            "url": link.url,
            "expires_at": link.expires_at,
            "period": _period(period.date_from, period.date_to),
            "requested_period": _period(period.requested_from, period.requested_to),
            "processed_period": _period(period.processed.first_day, period.processed.last_day),
            "complete": period.complete,
            "data_version": state.version,
            "cached": cached,
        }, headers=NO_STORE)

    return app


def build() -> FastAPI:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    return create_app()
