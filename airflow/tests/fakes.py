"""Заменители PostgreSQL и ClickHouse для тестов шагов ETL."""

from types import SimpleNamespace

from reports_etl import sql


class FakeCursor:
    def __init__(self, conn, name):
        self.conn = conn
        self.name = name
        self.itersize = None
        self._rows = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, query, params=None):
        self.conn.executed.append((self.name, query, params))
        self._rows = list(self.conn.results[query])

    def fetchall(self):
        rows, self._rows = self._rows, []
        return rows

    def fetchmany(self, size):
        rows, self._rows = self._rows[:size], self._rows[size:]
        return rows


class FakeConnection:
    def __init__(self, results: dict):
        self.results = results
        self.executed = []
        self.cursors = []

    def cursor(self, name=None):
        cur = FakeCursor(self, name)
        self.cursors.append(cur)
        return cur


class FakeClickHouse:
    def __init__(self):
        self.calls = []
        self.tables: dict[str, list] = {}
        self.stage_count_override = None
        self.mart_rows = 0

    def command(self, query, parameters=None):
        self.calls.append(("command", query, parameters))
        if query.startswith("TRUNCATE TABLE "):
            self.tables[query.removeprefix("TRUNCATE TABLE ")] = []
        if query == sql.DROP_STAGE_DAY:
            self.tables["reports.telemetry_events_stage"] = [
                r for r in self.tables.get("reports.telemetry_events_stage", []) if r[-1] != parameters["day"]
            ]

    def insert(self, table, data, column_names):
        self.calls.append(("insert", table, len(data)))
        assert all(len(row) == len(column_names) for row in data)
        self.tables.setdefault(table, []).extend(data)

    def query(self, query, parameters=None):
        self.calls.append(("query", query, parameters))
        if query == sql.COUNT_STAGE_DAY:
            rows = [r for r in self.tables.get("reports.telemetry_events_stage", []) if r[-1] == parameters["day"]]
            count = len(rows) if self.stage_count_override is None else self.stage_count_override
            return SimpleNamespace(result_rows=[(count,)])
        if query == sql.COUNT_MART_DAY:
            return SimpleNamespace(result_rows=[(self.mart_rows,)])
        raise AssertionError(f"unexpected query {query}")
