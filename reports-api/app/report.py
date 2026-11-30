"""Выбор периода отчета и сборка ответа из строк витрины."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from .repository import ProcessedPeriod


class PeriodError(Exception):
    def __init__(self, status_code: int, detail: str, processed: ProcessedPeriod | None = None):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail
        self.processed = processed


@dataclass(frozen=True)
class Period:
    requested_from: date
    requested_to: date
    date_from: date
    date_to: date
    processed: ProcessedPeriod

    @property
    def complete(self) -> bool:
        return (self.date_from, self.date_to) == (self.requested_from, self.requested_to)


def resolve_period(requested_from: date | None, requested_to: date | None, processed: ProcessedPeriod,
                   default_days: int, max_days: int) -> Period:
    """Ограничивает запрошенный период сутками, которые уже обработал Airflow."""
    if processed.last_day is None:
        raise PeriodError(409, "reports are not prepared yet", processed)
    # Без конца периода отчет строится до последних обработанных суток.
    req_to = requested_to or max(requested_from or processed.last_day, processed.last_day)
    req_from = requested_from or req_to - timedelta(days=default_days - 1)
    if req_from > req_to:
        raise PeriodError(422, "'from' must not be later than 'to'")
    if (req_to - req_from).days + 1 > max_days:
        raise PeriodError(422, f"period must not exceed {max_days} days")
    date_from = max(req_from, processed.first_day)
    date_to = min(req_to, processed.last_day)
    if date_from > date_to:
        raise PeriodError(409, "requested period is not processed yet", processed)
    return Period(req_from, req_to, date_from, date_to, processed)


def _period(first: date | None, last: date | None) -> dict:
    return {"from": first.isoformat() if first else None, "to": last.isoformat() if last else None}


def _day(row: dict) -> dict:
    return {
        "date": row["report_date"].isoformat(),
        "events_count": row["events_count"],
        "movement_counts": dict(sorted(row["movement_counts"].items())),
        "avg_response_ms": round(row["avg_response_ms"], 1),
        "p95_response_ms": round(row["p95_response_ms"], 1),
        "max_response_ms": row["max_response_ms"],
        "slow_events_count": row["slow_events_count"],
        "errors_count": row["errors_count"],
        "avg_myo_amplitude_uv": round(row["avg_myo_amplitude_uv"], 1),
        "min_battery_level": row["min_battery_level"],
        "avg_battery_level": round(row["avg_battery_level"], 1),
    }


def _summary(rows: list[dict]) -> dict:
    # Итоги за период считаются по суточным агрегатам витрины, без обращения к сырым событиям.
    events = sum(r["events_count"] for r in rows)
    movements: dict[str, int] = {}
    for r in rows:
        for name, count in r["movement_counts"].items():
            movements[name] = movements.get(name, 0) + count
    slow = sum(r["slow_events_count"] for r in rows)
    weighted = sum(r["avg_response_ms"] * r["events_count"] for r in rows)
    return {
        "days_with_data": len(rows),
        "events_count": events,
        "movement_counts": dict(sorted(movements.items())),
        "avg_response_ms": round(weighted / events, 1) if events else None,
        "max_p95_response_ms": round(max(r["p95_response_ms"] for r in rows), 1),
        "max_response_ms": max(r["max_response_ms"] for r in rows),
        "slow_events_count": slow,
        "slow_events_share": round(slow / events, 4) if events else None,
        "errors_count": sum(r["errors_count"] for r in rows),
        "min_battery_level": min(r["min_battery_level"] for r in rows),
    }


def build_report(username: str, rows: list[dict], period: Period, slow_response_ms: int,
                 now: datetime | None = None) -> dict:
    prostheses: dict[str, dict] = {}
    for row in rows:
        item = prostheses.setdefault(row["prosthesis_serial"], {
            "serial_number": row["prosthesis_serial"],
            "model": row["prosthesis_model"],
            "rows": [],
        })
        item["rows"].append(row)
    customer_name = rows[0]["customer_name"] if rows else None
    return {
        "username": username,
        "customer_name": customer_name,
        "generated_at": (now or datetime.now(timezone.utc)).isoformat(timespec="seconds"),
        "period": _period(period.date_from, period.date_to),
        "requested_period": _period(period.requested_from, period.requested_to),
        "processed_period": _period(period.processed.first_day, period.processed.last_day),
        "complete": period.complete,
        "slow_response_threshold_ms": slow_response_ms,
        "prostheses": [
            {
                "serial_number": p["serial_number"],
                "model": p["model"],
                "summary": _summary(p["rows"]),
                "days": [_day(r) for r in p["rows"]],
            }
            for p in prostheses.values()
        ],
    }
