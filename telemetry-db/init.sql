-- БД телеметрии протезов: события, которые чип отправляет через 4G-модуль.
-- Протез связан с CRM по серийному номеру.

CREATE TABLE prosthesis_events (
    id                 bigserial PRIMARY KEY,
    prosthesis_serial  text NOT NULL,
    event_time         timestamptz NOT NULL,
    movement_type      text NOT NULL,
    response_ms        smallint NOT NULL,
    myo_amplitude_uv   real NOT NULL,
    battery_level      smallint NOT NULL CHECK (battery_level BETWEEN 0 AND 100),
    error_code         text
);

-- ETL выбирает события за сутки: индекс по времени события.
CREATE INDEX prosthesis_events_time_idx ON prosthesis_events (event_time);

-- Демонстрационные данные: событие каждые 5 минут за последние 14 суток и текущие сутки.
-- У протеза BP-0004 передача данных в реальном времени отключена пользователем, событий нет.
SELECT setseed(0.42);

INSERT INTO prosthesis_events
    (prosthesis_serial, event_time, movement_type, response_ms, myo_amplitude_uv, battery_level, error_code)
SELECT
    p.serial,
    t.ts,
    (ARRAY['grip', 'pinch', 'release', 'rotate'])[1 + floor(random() * 4)::int],
    (40 + floor(power(random(), 2) * 110))::smallint,
    round((50 + random() * 150)::numeric, 1)::real,
    (100 - floor(extract(epoch FROM t.ts - date_trunc('day', t.ts)) / 1080))::smallint,
    CASE WHEN random() < 0.01 THEN 'E_SENSOR_NOISE' END
FROM unnest(ARRAY['BP-0001', 'BP-0002', 'BP-0003', 'BP-0005', 'BP-0006']) AS p (serial)
CROSS JOIN generate_series(
    date_trunc('day', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC' - interval '14 days',
    now(),
    interval '5 minutes'
) AS t (ts);

CREATE ROLE etl_reader LOGIN PASSWORD 'etl_reader_password';
GRANT CONNECT ON DATABASE telemetry TO etl_reader;
GRANT USAGE ON SCHEMA public TO etl_reader;
GRANT SELECT ON prosthesis_events TO etl_reader;
