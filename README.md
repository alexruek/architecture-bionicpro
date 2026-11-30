# BionicPRO

Проектная работа 9 спринта курса "Архитектор ПО": безопасность входа, отчеты по работе протезов, снижение нагрузки на БД.

## Задание 1. Повышение безопасности системы

- Вход через Keycloak по authorization code flow с PKCE.
- Токены IdP не передаются фронтенду: их получает и хранит сервис bionicpro-auth, браузер получает только cookie сессии с флагами HttpOnly и Secure. Сессия ротируется при каждом обращении к защищенным ресурсам, access_token обновляется через refresh_token.
- Пользователи представительства в другой стране аутентифицируются по LDAP без копирования их персональных данных в Keycloak, группы LDAP отображаются на роли realm.
- Обязательный OTP (Google Authenticator, FreeOTP) для всех пользователей.
- Вход через Яндекс ID (Identity Brokering) с запросом согласия на использование профиля.

Архитектура: `diagrams/bionicpro-c4-security.drawio`, решения и разбор противоречий задания: `docs/decisions.md`, проверка: `docs/checks.md`.

## Задание 2. Разработка сервиса отчетов

- DAG `reports_mart` в Airflow раз в сутки забирает срез клиентов и протезов из CRM и события телеметрии за прошедшие сутки, загружает их в ClickHouse и собирает витрину `reports.user_prosthesis_daily`: агрегаты телеметрии по протезу за сутки вместе с данными клиента.
- Сервис reports-api отдает `GET /reports` только владельцу протезов: пользователь определяется по access_token, который передает bionicpro-auth. Отчет читается из витрины и только за сутки, которые уже обработал Airflow.
- В веб-приложении кнопка Download Report с выбором периода, просмотром и сохранением отчета.

Архитектура: `diagrams/bionicpro-c4-reports.drawio`, решения: `docs/decisions.md`, проверка: `docs/checks.md`.

## Задание 3. Снижение нагрузки на базу данных

- reports-api хранит готовые отчеты в MinIO (S3 API). Ключ объекта содержит токен пользователя, версию данных витрины и период, поэтому отчет для одной версии данных собирается из ClickHouse один раз, а повторные запросы витрину не читают.
- Вместо отчета `GET /reports` возвращает подписанную ссылку с ограниченным сроком действия на CDN. CDN эмулирует Nginx: проверяет подпись и кеширует отчеты по пути объекта.
- После сборки витрины в Airflow меняется версия данных, отчеты получают новые ключи и адреса, поэтому кеш CDN не нужно сбрасывать. Устаревшие объекты удаляет lifecycle-правило бакета.

Архитектура: `diagrams/bionicpro-c4-reports-cdn.drawio`, решения: `docs/decisions.md`, проверка: `docs/checks.md`.

## Структура репозитория

| Путь | Назначение |
| --- | --- |
| `airflow/` | Образ Airflow, DAG витрины отчетов и тесты шагов ETL |
| `bionicpro-auth/` | Сервис входа и сессий (Python, FastAPI) и его тесты |
| `clickhouse/` | Схема OLAP-хранилища отчетов и пользователи ClickHouse |
| `config/defaults.toml` | Параметры по умолчанию стенда |
| `crm-db/` | Схема и демонстрационные данные CRM |
| `diagrams/` | Диаграммы C4 в draw.io |
| `docs/` | Решения и инструкции по проверке |
| `frontend/` | Веб-приложение отчетов (React) и конфигурация nginx |
| `keycloak/` | Образ Keycloak с провайдером Яндекс ID, realm для импорта и экспорт после настройки |
| `ldap/` | Пользователи и группы каталога представительства |
| `minio/` | Настройка MinIO: бакет отчетов, политики доступа, lifecycle-правило |
| `nginx/` | Конфигурация CDN (Nginx): reverse proxy с кешем и проверкой подписи ссылок |
| `reports-api/` | Сервис отчетов (Python, FastAPI) и его тесты |
| `telemetry-db/` | Схема и демонстрационные данные телеметрии протезов |
| `tests/` | Тесты согласованности конфигураций и диаграмм |

## Запуск

```bash
docker compose up -d --build
```

Приложение: http://localhost:3000, Keycloak: http://localhost:8080, Airflow: http://localhost:8081, CDN: http://localhost:8090, консоль MinIO: http://localhost:9001. Перед первым запуском нужен файл `.env` с данными приложения Яндекс ID, порядок описан в `docs/checks.md`.

## Тесты

```bash
pip install -r tests/requirements.txt -r bionicpro-auth/requirements-dev.txt -r reports-api/requirements-dev.txt -r airflow/requirements-dev.txt
pytest -q
(cd bionicpro-auth && pytest -q)
(cd reports-api && pytest -q)
(cd airflow && pytest -q)
```
