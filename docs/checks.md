# Проверка решения

## Задание 1. Повышение безопасности системы

### 1. Автотесты

Нужен Python 3.11 или новее.

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r tests/requirements.txt -r bionicpro-auth/requirements-dev.txt
pytest -q
(cd bionicpro-auth && pytest -q)
```

Ожидаемый результат: обе команды завершаются строкой `passed` без `failed` и `error`.

Что проверяют тесты:

- `tests/` - значения в `keycloak/realm-export.json`, `docker-compose.yaml`, `keycloak/Dockerfile`, `frontend/nginx.conf` совпадают с `config/defaults.toml`; во фронтенде нет работы с токенами и Keycloak; ldif согласован с ролями realm; элементы и стрелки диаграммы соответствуют легенде.
- `bionicpro-auth/tests/` - PKCE S256, проверка state и nonce, флаги cookie, отсутствие токенов в ответах и в открытом виде в Redis, ротация session id и окно grace, обновление access_token через refresh_token, завершение сессии при отклоненном refresh_token, проксирование с Bearer, logout с проверкой Origin.

### 2. Приложение Яндекс ID

1. Создать приложение на https://oauth.yandex.ru/client/new, платформа "Веб-сервисы".
2. Redirect URI: `http://localhost:8080/realms/reports-realm/broker/yandex/endpoint`.
3. Доступы: "Доступ к адресу электронной почты", "Доступ к логину, имени и фамилии, полу".
4. В корне репозитория создать файл `.env` (он в `.gitignore`):

```bash
cat > .env <<'EOF'
YANDEX_CLIENT_ID=<ClientID приложения>
YANDEX_CLIENT_SECRET=<Client secret приложения>
TOKEN_ENCRYPTION_KEY=<результат команды ниже>
EOF
python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

### 3. Запуск стенда

Realm импортируется только в пустую БД Keycloak, поэтому перед проверкой старые данные удаляются.

```bash
docker compose down
rm -rf postgres-keycloak-data
docker compose up -d --build
docker compose ps
```

Ожидаемый результат: сервисы `keycloak_db`, `keycloak`, `openldap`, `redis`, `bionicpro-auth`, `frontend` в состоянии `running`.

```bash
docker compose logs keycloak | grep -E "imported|Listening"
curl -s http://localhost:8080/realms/reports-realm/.well-known/openid-configuration | python3 -m json.tool | grep -E '"issuer"|code_challenge'
curl -s http://localhost:8000/health
```

Ожидаемый результат: в логе строка `Realm 'reports-realm' imported`; issuer `http://localhost:8080/realms/reports-realm`, в `code_challenge_methods_supported` есть `S256`; health возвращает `{"status":"ok"}`.

Если сборка образа Keycloak падает на загрузке `keycloak-russian-providers`, проверить наличие версии из `config/defaults.toml` на https://repo1.maven.org/maven2/ru/playa/keycloak/keycloak-russian-providers/.

### 4. Вход пользователя представительства (LDAP + OTP)

1. Открыть http://localhost:3000 в окне инкогнито, нажать Login.
2. Ввести `john.doe` / `password` (пользователь из `ldap/config.ldif`).
3. Ожидаемый результат: Keycloak требует настроить OTP и показывает QR-код. Отсканировать его в Google Authenticator или FreeOTP, ввести код.
4. Ожидаемый результат: экран согласия BionicPRO на доступ к профилю. Нажать Yes.
5. Ожидаемый результат: возврат на http://localhost:3000, надпись `Signed in as john.doe`.
6. Выйти (Logout), снова войти: после пароля Keycloak запрашивает одноразовый код. С неверным кодом вход не выполняется.

Роли из групп LDAP:

```bash
docker compose exec openldap ldapsearch -x -H ldap://localhost -b ou=Groups,dc=example,dc=com -D cn=admin,dc=example,dc=com -w admin member
```

В приложении после входа запрос `GET /auth/session` (DevTools, Network) возвращает у `john.doe` роль `prothetic_user`, у `jane.smith` роль `user`.

Данные представительства не импортированы в Keycloak: в админке http://localhost:8080/admin (admin / admin), realm `reports-realm`, Users, поиск `*` показывает пользователя `john.doe` с пометкой федерации, а в таблице БД его ФИО нет:

```bash
docker compose exec keycloak_db psql -U keycloak_user -d keycloak_db -c "select username from user_entity where realm_id='reports-realm';"
```

Ожидаемый результат: в списке только локальные пользователи realm, без `john.doe`, `jane.smith`, `alex.johnson`.

### 5. PKCE и отсутствие токенов в браузере

1. DevTools, Network, включить Preserve log, войти заново.
2. Запрос `GET /auth/login` отвечает 302 на `.../protocol/openid-connect/auth` с параметрами `code_challenge` и `code_challenge_method=S256`.
3. Запрос без PKCE отклоняется Keycloak:

```bash
curl -s -o /dev/null -w "%{http_code} %{redirect_url}\n" "http://localhost:8080/realms/reports-realm/protocol/openid-connect/auth?client_id=bionicpro-auth&response_type=code&redirect_uri=http%3A%2F%2Flocalhost%3A3000%2Fauth%2Fcallback&scope=openid"
```

Ожидаемый результат: 302 на redirect URI с `error=invalid_request` и `error_description=Missing+parameter%3A+code_challenge_method`. С `code_challenge_method=plain` Keycloak тоже отвечает `invalid_request`: разрешен только метод из `config/defaults.toml`.

4. Application, Cookies, http://localhost:3000: есть только `bionicpro_session` с отметками HttpOnly и Secure. Local Storage и Session Storage пустые. Ни в одном ответе `/auth/*` нет `access_token` и `refresh_token`.

### 6. Ротация сессии и обновление токена

1. Запомнить значение `bionicpro_session`, обновить страницу: значение cookie изменилось, ответ `GET /auth/session` содержит заголовок `Set-Cookie` с новым id.
2. Подождать дольше времени жизни access_token и обновить страницу.

```bash
docker compose logs bionicpro-auth | grep -E "session created|access token refreshed"
```

Ожидаемый результат: после ожидания появляется строка `access token refreshed`, пользователь остается в системе.

3. Токены в Redis зашифрованы, ключи - хеши session id:

```bash
docker compose exec redis redis-cli --scan --pattern 'bionicpro:session:*'
docker compose exec redis sh -c 'redis-cli --scan --pattern "bionicpro:session:*" | head -1 | xargs redis-cli GET'
```

Ожидаемый результат: значения полей `access_token` и `refresh_token` начинаются с `gAAAA` (Fernet), JWT вида `eyJ...` в открытом виде нет.

### 7. Вход через Яндекс ID

1. На http://localhost:3000 нажать Login with Yandex ID.
2. Ожидаемый результат: страница Яндекса с запросом доступа к профилю, затем экран Keycloak с обязательной настройкой OTP, затем экран согласия BionicPRO, затем возврат в приложение с `Signed in as <логин Яндекса>`.
3. В админке Keycloak, Users, у пользователя вкладка Identity provider links содержит `yandex`, вкладка Attributes содержит `yandex_id`, `yandex_login`.

### 8. Экспорт realm

```bash
TOKEN=$(curl -s -d client_id=admin-cli -d username=admin -d password=admin -d grant_type=password \
  http://localhost:8080/realms/master/protocol/openid-connect/token | python3 -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')
curl -s -X POST -H "Authorization: Bearer $TOKEN" \
  "http://localhost:8080/admin/realms/reports-realm/partial-export?exportClients=true&exportGroupsAndRoles=true" \
  | python3 -m json.tool --no-ensure-ascii > keycloak/keycloak-results-export.json
grep -o '"[*]\{10\}"' keycloak/keycloak-results-export.json | wc -l
```

Ожидаемый результат: файл создан, секреты клиентов, LDAP и Яндекса замаскированы: команда выводит ненулевое число замаскированных значений.

## Задание 2. Разработка сервиса отчетов

### 1. Автотесты

```bash
. .venv/bin/activate
pip install -r tests/requirements.txt -r reports-api/requirements-dev.txt -r airflow/requirements-dev.txt
pytest -q
(cd reports-api && pytest -q)
(cd airflow && pytest -q)
```

Ожидаемый результат: все команды завершаются строкой `passed` без `failed` и `error`. В `airflow` тест структуры DAG (`tests/test_dag.py`) выполняется, только если установлен Apache Airflow, иначе он отмечен как `skipped`. DAG в контейнере проверяется в разделе 3.

Что проверяют тесты:

- `tests/` - переменные окружения reports-api и Airflow, образы, пароли и права пользователей ClickHouse и ролей источников совпадают между `docker-compose.yaml`, SQL-скриптами, `clickhouse/users.d/reports-users.xml` и `config/defaults.toml`; ключ сортировки витрины начинается с `username`; в OLAP не копируются контакты; у access_token есть audience reports-api; фронтенд не передает логин в запрос отчета; клиенты CRM есть в realm или LDAP; диаграмма отчетов соответствует легенде.
- `reports-api/tests/` - 401 без токена, с чужой подписью, истекшим сроком, другим issuer, audience или клиентом; 403 без роли и при запросе чужого отчета, в том числе для администратора; период обрезается обработанными сутками, 409 для необработанного периода, 422 для неверного периода; итоги за период по суточным строкам витрины.
- `airflow/tests/` - загрузка телеметрии за сутки UTC порциями и повторно без дублей, остановка при расхождении числа строк, отметка суток только после сборки витрины, расписание и порядок задач DAG.

### 2. Запуск стенда

В realm добавлен маппер audience для reports-api, поэтому БД Keycloak пересоздается, а OTP нужно настроить заново.

```bash
docker compose down
rm -rf postgres-keycloak-data
docker compose up -d --build
docker compose ps
```

Ожидаемый результат: кроме сервисов задания 1 запущены `crm-db`, `telemetry-db`, `clickhouse`, `airflow-db`, `airflow`, `reports-api`; у `crm-db`, `telemetry-db`, `clickhouse`, `airflow-db` статус `healthy`.

Источники данных:

```bash
docker compose exec crm-db psql -U crm_admin -d crm -c "select c.username, p.serial_number, p.model from prostheses p join customers c on c.id = p.customer_id order by 2;"
docker compose exec telemetry-db psql -U telemetry_admin -d telemetry -c "select prosthesis_serial, count(*), min(event_time)::date, max(event_time)::date from prosthesis_events group by 1 order by 1;"
```

Ожидаемый результат: в CRM шесть протезов `BP-0001`-`BP-0006`, у `prothetic1` два протеза. В телеметрии события пяти протезов за 14 прошедших суток и текущие сутки, у `BP-0004` событий нет.

### 3. Airflow DAG

```bash
docker compose exec airflow airflow dags list-import-errors
docker compose exec airflow airflow dags list-runs -d reports_mart -o table
```

Ожидаемый результат: `No data found` для ошибок импорта. Запуски типа scheduled с даты начала из `config/defaults.toml` до вчерашних суток, все в состоянии `success`. Первый проход по всем суткам занимает несколько минут.

Веб-интерфейс: http://localhost:8081 (admin / admin), DAG `reports_mart` активен, в Graph три задачи: `check_crm_replica` и `load_telemetry` перед `build_mart` (до задания 4 вместо `check_crm_replica` была `load_crm_snapshot`). В логе `build_mart` строка `Returned value was: {'rows': 5, 'unmatched_serials': []}` для суток с телеметрией.

### 4. Витрина в ClickHouse

Запросы выполняются от пользователя reports-api.

```bash
CH="curl -s -u reports_api:reports_api_password http://localhost:8123/ --data-binary"
$CH "SELECT report_date, rows_count FROM reports.mart_loaded_days FINAL ORDER BY report_date FORMAT PrettyCompact"
$CH "SELECT username, prosthesis_serial, report_date, events_count, round(avg_response_ms, 1) AS avg_ms, slow_events_count FROM reports.user_report_daily FINAL WHERE username = 'prothetic1' ORDER BY report_date DESC, prosthesis_serial LIMIT 4 FORMAT PrettyCompact"
$CH "SELECT count() FROM reports.crm_customers"
```

Ожидаемый результат: в `mart_loaded_days` сутки с даты начала до вчерашних, для суток с телеметрией `rows_count` 5. У `prothetic1` строки по `BP-0001` и `BP-0002`, по 288 событий за полные сутки. Последний запрос завершается ошибкой `Code: 497` (ACCESS_DENIED): реплика CRM пользователю reports-api недоступна.

### 5. Доступ к API без аутентификации

```bash
curl -s -o /dev/null -w "%{http_code}\n" http://localhost:3000/api/reports
curl -s -i http://localhost:8001/reports | head -1
curl -s -o /dev/null -w "%{http_code}\n" -H "Authorization: Bearer abc" http://localhost:8001/reports
```

Ожидаемый результат: `401`, `HTTP/1.1 401 Unauthorized`, `401`.

### 6. Отчет в UI

1. Открыть http://localhost:3000 в окне инкогнито, войти `prothetic1` / `prothetic123`, настроить OTP.
2. Нажать Download Report без дат. Ожидаемый результат: отчет по `BP-0001` и `BP-0002` с итогами и таблицей по суткам, период заканчивается вчерашними сутками, над таблицами предупреждение, что запрошенный период обработан не полностью (по умолчанию период начинается раньше даты начала DAG).
3. Указать From и To внутри обработанного периода, нажать Download Report. Ожидаемый результат: отчет без предупреждения.
4. Указать To - сегодняшнюю дату. Ожидаемый результат: отчет до вчерашних суток и предупреждение о необработанном периоде.
5. Указать From и To - завтрашнюю дату. Ожидаемый результат: ошибка `requested period is not processed yet. Data is processed up to <вчерашние сутки>.`
6. Нажать Save as JSON. Ожидаемый результат: скачан файл `report-prothetic1-<from>-<to>.json`.

```bash
docker compose logs reports-api | grep "report for"
```

Ожидаемый результат: строки `report for prothetic1: <from>..<to>, data version <версия>, generated` (после задания 3 повторный запрос того же периода дает `found in storage`, подробнее в разделе задания 3).

### 7. Только собственный отчет

1. Под `prothetic1` в DevTools, Console выполнить:

```js
fetch('/api/reports?username=prothetic2').then(r => r.status)
fetch('/api/reports?username=prothetic1').then(r => r.status)
```

Ожидаемый результат: `403` и `200`. В логе reports-api строка `user prothetic1 requested report of prothetic2`.

2. Выйти и войти `user1` / `password123` (роль `user`). Download Report. Ожидаемый результат: ошибка `report is available only to prosthesis users.`
3. Войти `prothetic3` / `prothetic123`. Ожидаемый результат: `No prosthesis data for this period.` (передача телеметрии отключена).
4. Войти `john.doe` / `password` (LDAP). Ожидаемый результат: отчет по `BP-0005`.

## Задание 3. Снижение нагрузки на базу данных

### 1. Автотесты

```bash
. .venv/bin/activate
pip install -r tests/requirements.txt -r reports-api/requirements-dev.txt
pytest -q
(cd reports-api && pytest -q)
```

Ожидаемый результат: обе команды завершаются строкой `passed` без `failed` и `error`.

Что проверяют тесты:

- `tests/` - образы MinIO, mc и Nginx, переменные reports-api и `minio-init` совпадают с `config/defaults.toml`; порт S3 API не опубликован; права учетной записи reports-api ограничены бакетом отчетов; анонимно разрешено только чтение объектов без листинга; срок lifecycle-правила; в конфигурации Nginx проверка подписи с тем же секретом, что у reports-api, ключ кеша без параметров подписи, срок кеша, `Cache-Control` браузера и CORS только для фронтенда; фронтенд загружает отчет без cookie; диаграмма соответствует легенде.
- `reports-api/tests/` - первый запрос собирает отчет и записывает его в хранилище, повторный отдает ссылку без чтения витрины; новая версия данных дает новый объект, старый не перезаписывается; состояние витрины читается не чаще времени жизни; ключ не содержит логина и различается у пользователей; подпись ссылки совпадает с формулой `secure_link_md5`; 503 при недоступном хранилище без чтения витрины; отклоненные запросы не обращаются к хранилищу.

### 2. Запуск стенда

```bash
docker compose up -d --build
docker compose ps -a minio minio-init cdn reports-api
docker compose logs minio-init | tail -3
```

Ожидаемый результат: `minio` в состоянии `healthy`, `minio-init` завершен с кодом 0 (`Exited (0)`), `cdn` и `reports-api` в состоянии `running`. Последняя строка лога `minio-init`: `minio is ready: bucket bionicpro-reports`.

```bash
curl -s -o /dev/null -w "%{http_code}\n" http://localhost:9000/minio/health/live
curl -s -o /dev/null -w "%{http_code}\n" http://localhost:8090/
```

Ожидаемый результат: `000` (S3 API наружу не опубликован) и `404` (CDN отвечает, но вне пути отчетов ничего не отдает). Консоль MinIO: http://localhost:9001 (minio_user / minio_password).

### 3. Настройки MinIO

```bash
docker compose run --rm --entrypoint sh minio-init -c '
  mc alias set local "$MINIO_URL" "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null
  mc anonymous get-json "local/$REPORTS_BUCKET"
  mc ilm rule ls "local/$REPORTS_BUCKET"
  mc admin user info local "$REPORTS_API_ACCESS_KEY"'
```

Ожидаемый результат: анонимная политика содержит только `s3:GetObject` на `arn:aws:s3:::bionicpro-reports/*`; одно правило `expire-old-reports` со сроком из `config/defaults.toml`; у пользователя `reports_api` статус `enabled` и политика `reports-api-rw`.

### 4. Отчет через S3 и CDN

1. Открыть http://localhost:3000 в окне инкогнито, войти `prothetic1` / `prothetic123`. DevTools, Network, включить Preserve log.
2. Нажать Download Report. Ожидаемый результат: отчет показан, в Network два запроса:
   - `GET /api/reports` - 200, в ответе `url` вида `http://localhost:8090/reports/<32 hex>/<16 hex>/<from>_<to>.json?md5=...&expires=...`, `cached: false`; логина `prothetic1` в `url` нет;
   - `GET http://localhost:8090/reports/...` - 200, заголовки `X-Cache-Status: MISS`, `Cache-Control: private, max-age=...`, `Access-Control-Allow-Origin: http://localhost:3000`, в запросе нет cookie.
3. Нажать Download Report еще раз. Ожидаемый результат: `GET /api/reports` с `cached: true` и тем же путем в `url`, но другими `md5` и `expires`; запрос к CDN с `X-Cache-Status: HIT`.

```bash
docker compose logs reports-api | grep "report for" | tail -2
docker compose run --rm --entrypoint sh minio-init -c '
  mc alias set local "$MINIO_URL" "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null
  mc ls -r "local/$REPORTS_BUCKET"'
```

Ожидаемый результат: строки `... data version <версия>, generated` и `... data version <версия>, found in storage`; в бакете объект `<32 hex>/<16 hex>/<from>_<to>.json`.

### 5. Снижение нагрузки на ClickHouse

1. Под `prothetic1` нажать Download Report пять раз подряд без изменения дат (в пределах `mart_state_ttl_seconds` из `config/defaults.toml`).
2. Сразу после этого посчитать запросы reports-api к ClickHouse за последние две минуты:

```bash
docker compose exec clickhouse clickhouse-client -q "SYSTEM FLUSH LOGS"
docker compose exec clickhouse clickhouse-client -q "
  SELECT countIf(query LIKE '%FROM user_report_daily%') AS mart_reads,
         countIf(query LIKE '%FROM mart_loaded_days%') AS state_reads
  FROM system.query_log
  WHERE user = 'reports_api' AND type = 'QueryFinish' AND event_time > now() - INTERVAL 2 MINUTE
  FORMAT PrettyCompact"
```

Ожидаемый результат: `mart_reads` не больше 1 (0, если отчет за этот период уже собран в разделе 4), `state_reads` не больше 1. До задания 3 каждый из пяти запросов читал витрину.

### 6. Подпись и срок ссылки

Скопировать `url` из ответа `GET /api/reports` (DevTools, Network, Response):

```bash
URL='<url из ответа>'
curl -s -o /dev/null -D - "$URL" | grep -iE "^HTTP|x-cache-status"
curl -s -o /dev/null -w "%{http_code}\n" "${URL%%\?*}"
curl -s -o /dev/null -w "%{http_code}\n" "${URL/md5=/md5=A}"
curl -s -o /dev/null -w "%{http_code}\n" -X PUT --data x "$URL"
```

Ожидаемый результат: `HTTP/1.1 200 OK` и `X-Cache-Status: HIT`; `403` без подписи; `403` с измененной подписью; `404` для записи через CDN. Через время дольше `link_ttl_seconds` из `config/defaults.toml` тот же `$URL` отвечает `410`.

### 7. Обновление данных и кеша CDN

Пересобрать последние обработанные сутки, как после исправления данных:

```bash
DAY=$(python3 -c "import datetime; print(datetime.date.today() - datetime.timedelta(days=1))")
docker compose exec airflow airflow tasks clear reports_mart -t build_mart -s "$DAY" -e "$DAY" -y
docker compose exec airflow airflow dags list-runs -d reports_mart -o table | head -4
```

Дождаться состояния `success` у запуска за `$DAY`, подождать дольше `mart_state_ttl_seconds` и нажать Download Report.

Ожидаемый результат: в ответе `GET /api/reports` новое значение `data_version`, `cached: false`, в `url` новый средний сегмент пути; запрос к CDN с `X-Cache-Status: MISS`, повторный - `HIT`. В бакете рядом со старым объектом появился новый, старый не изменился.

### 8. Недоступность MinIO

```bash
docker compose stop minio
curl -s -o /dev/null -D - "$URL" | grep -iE "^HTTP|x-cache-status"
```

Ожидаемый результат (пока ссылка из раздела 6 не истекла): `HTTP/1.1 200 OK`, отчет отдан из кеша CDN. В UI выбрать новый период и нажать Download Report: ошибка `object storage is unavailable.` В логе reports-api строка `object storage is unavailable`, запроса к витрине нет.

```bash
docker compose start minio
```

## Задание 4. Повышение оперативности и стабильности работы CRM

### 1. Автотесты

```bash
. .venv/bin/activate
pip install -r tests/requirements.txt -r reports-api/requirements-dev.txt -r airflow/requirements-dev.txt
pytest -q
(cd airflow && pytest -q)
(cd reports-api && pytest -q)
```

Ожидаемый результат: все команды завершаются строкой `passed` без `failed` и `error`.

Что проверяют тесты:

- `tests/` - у БД CRM логический WAL и предел удерживаемого WAL из `config/defaults.toml`; у Airflow нет подключения к БД CRM, роли ETL в CRM нет; роль Debezium с правом репликации и только SELECT на таблицы из `cdc_tables`, тот же пароль в коннекторе; публикация на эти таблицы и `REPLICA IDENTITY FULL`; конфигурация коннектора (слот, публикация, таблицы, исключение email и телефона, плоский JSON, признак удаления, сжатые топики); образы и параметры Kafka и Kafka Connect; регистрация коннектора PUT-запросом; таблицы Kafka в ClickHouse читают топики коннектора, их столбцы совпадают со столбцами таблиц CRM без исключенных и служебными полями; реплика на ReplacingMergeTree с версией и признаком удаления; ошибки разбора идут в отдельную таблицу; витрину пишет MaterializedView на вставку в `telemetry_daily`, столбцы представления совпадают со столбцами витрины; reports-api и его права переведены на новую витрину; диаграмма соответствует легенде.
- `airflow/tests/` - проверка реплики CRM останавливает DAG, пока реплика пуста; в SQL DAG нет таблиц БД CRM; агрегаты телеметрии вставляются одним запросом без присоединения CRM; сутки отмечаются после сборки витрины; протезы без записи в CRM выводятся в журнал; порядок задач DAG.

### 2. Запуск стенда

Схема ClickHouse и параметры БД CRM изменились, контейнеры пересоздаются. БД Keycloak сохраняется, OTP настраивать заново не нужно.

```bash
docker compose down
docker compose up -d --build
docker compose ps -a crm-db kafka kafka-connect debezium-init clickhouse airflow reports-api
docker compose logs debezium-init | tail -2
```

Ожидаемый результат: `crm-db`, `kafka`, `clickhouse` в состоянии `healthy`, `kafka-connect`, `airflow`, `reports-api` в состоянии `running`, `debezium-init` завершен с кодом 0 (`Exited (0)`). Последняя строка лога `debezium-init`: `connector crm-connector is running`.

### 3. Коннектор, слот и топики

```bash
curl -s http://localhost:8083/connectors/crm-connector/status; echo
docker compose exec crm-db psql -U crm_admin -d crm -c "select slot_name, plugin, active, wal_status from pg_replication_slots;"
docker compose exec kafka /opt/kafka/bin/kafka-topics.sh --bootstrap-server localhost:9092 --describe --topic crm.public.customers
docker compose exec kafka /opt/kafka/bin/kafka-console-consumer.sh --bootstrap-server localhost:9092 --topic crm.public.customers --from-beginning --max-messages 2
```

Ожидаемый результат:

- у коннектора и задачи `"state":"RUNNING"`;
- слот `debezium_crm`, плагин `pgoutput`, `active` = `t`, `wal_status` = `reserved`;
- у топика `PartitionCount: 1` и `cleanup.policy=compact`;
- два сообщения JSON со столбцами `id`, `username`, `full_name`, `country`, операцией `"r"` (начальный снимок), позицией в WAL, временем изменения и признаком удаления `"false"`. Полей `email` и `phone` нет.

### 4. Реплика CRM в ClickHouse

```bash
CHC="docker compose exec clickhouse clickhouse-client -q"
$CHC "SELECT customer_id, username, full_name, is_deleted FROM reports.crm_customers FINAL ORDER BY customer_id FORMAT PrettyCompact"
$CHC "SELECT serial_number, customer_id, model, installed_at FROM reports.crm_prostheses FINAL ORDER BY serial_number FORMAT PrettyCompact"
$CHC "SELECT count() FROM reports.crm_cdc_errors"
```

Ожидаемый результат: пять клиентов и шесть протезов, как в разделе 2 задания 2, `installed_at` - даты, а не числа. В таблице ошибок `0`.

### 5. Изменения CRM доходят до ClickHouse

```bash
CRM="docker compose exec crm-db psql -U crm_admin -d crm -c"
$CRM "insert into customers (username, full_name, email, country) values ('cdc.check', 'CDC Check', 'cdc@example.com', 'RU');"
$CRM "insert into prostheses (serial_number, customer_id, model, limb_side, installed_at) select 'BP-0100', id, 'BionicHand S1', 'left', current_date from customers where username = 'cdc.check';"
$CRM "update customers set full_name = 'CDC Check Updated' where username = 'cdc.check';"
sleep 10
$CHC "SELECT username, full_name, is_deleted FROM reports.crm_customers FINAL WHERE username = 'cdc.check' FORMAT PrettyCompact"
$CHC "SELECT serial_number, installed_at FROM reports.crm_prostheses FINAL WHERE serial_number = 'BP-0100' FORMAT PrettyCompact"
$CRM "delete from prostheses where serial_number = 'BP-0100'; delete from customers where username = 'cdc.check';"
sleep 10
$CHC "SELECT count() FROM reports.crm_customers FINAL WHERE username = 'cdc.check'"
$CHC "SELECT full_name, is_deleted, version FROM reports.crm_customers WHERE username = 'cdc.check' ORDER BY version FORMAT PrettyCompact"
```

Ожидаемый результат: после вставки и изменения в реплике одна строка `cdc.check` с `CDC Check Updated` и `is_deleted` = 0, протез `BP-0100` с сегодняшней датой. После удаления запрос с FINAL возвращает `0`, а без FINAL видны версии строки по возрастанию позиции в WAL, последняя с `is_deleted` = 1.

### 6. Витрина через MaterializedView

```bash
$CHC "SELECT name, engine FROM system.tables WHERE database = 'reports' ORDER BY name FORMAT PrettyCompact"
docker compose exec airflow airflow dags list-runs -d reports_mart -o table | head -5
$CHC "SELECT username, prosthesis_serial, report_date, events_count, slow_events_count FROM reports.user_report_daily FINAL WHERE username = 'prothetic1' ORDER BY report_date DESC, prosthesis_serial LIMIT 4 FORMAT PrettyCompact"
```

Ожидаемый результат:

- в базе `reports`: `crm_customers_queue` и `crm_prostheses_queue` с движком `Kafka`; `crm_customers_consumer`, `crm_prostheses_consumer`, два потребителя ошибок и `user_report_daily_mv` с движком `MaterializedView`; `crm_customers`, `crm_prostheses`, `telemetry_daily`, `user_report_daily`, `mart_loaded_days` с движком `ReplacingMergeTree`; таблиц `user_prosthesis_daily` нет;
- запуски DAG в состоянии `success`, в Graph задачи `check_crm_replica` и `load_telemetry` перед `build_mart`. Если DAG стартовал раньше, чем снимок CRM дошел до ClickHouse, в логе первой попытки `check_crm_replica` ошибка `CRM replica is empty`, следующая попытка успешна;
- у `prothetic1` строки по `BP-0001` и `BP-0002`, по 288 событий за полные сутки.

### 7. Отчет из новой витрины

1. Войти в http://localhost:3000 под `prothetic1`, нажать Download Report. Ожидаемый результат: отчет по `BP-0001` и `BP-0002`. После пересоздания стенда версия данных новая, поэтому отчет собирается из витрины.
2. Проверить, из какой таблицы читал reports-api:

```bash
$CHC "SYSTEM FLUSH LOGS"
$CHC "SELECT countIf(query LIKE '%FROM user_report_daily%') AS new_mart, countIf(query LIKE '%FROM user_prosthesis_daily%') AS old_mart FROM system.query_log WHERE user = 'reports_api' AND type = 'QueryFinish' AND event_time > now() - INTERVAL 5 MINUTE FORMAT PrettyCompact"
```

Ожидаемый результат: `new_mart` не меньше 1, `old_mart` = 0.

### 8. CRM не нагружается выгрузками

```bash
$CRM "select relname, seq_scan, idx_scan from pg_stat_user_tables order by relname;"
DAY=$(python3 -c "import datetime; print(datetime.date.today() - datetime.timedelta(days=1))")
docker compose exec airflow airflow tasks clear reports_mart -s "$DAY" -e "$DAY" -y
```

Дождаться состояния `success` у запуска за `$DAY` (`airflow dags list-runs`), затем:

```bash
$CRM "select relname, seq_scan, idx_scan from pg_stat_user_tables order by relname;"
$CRM "select usename, application_name, backend_type, state from pg_stat_activity where usename = 'debezium';"
```

Ожидаемый результат: счетчики `seq_scan` и `idx_scan` таблиц `customers` и `prostheses` после полного перезапуска суток не изменились: DAG к CRM не обращается. С CRM соединен только процесс `walsender` пользователя `debezium`.

### 9. Остановка Debezium не влияет на CRM

```bash
docker compose stop kafka-connect
$CRM "update customers set full_name = 'Prothetic Two (renamed)' where username = 'prothetic2';"
$CRM "select slot_name, active, wal_status from pg_replication_slots;"
docker compose start kafka-connect
sleep 60
curl -s http://localhost:8083/connectors/crm-connector/status; echo
$CHC "SELECT full_name FROM reports.crm_customers FINAL WHERE username = 'prothetic2'"
$CRM "update customers set full_name = 'Prothetic Two' where username = 'prothetic2';"
```

Ожидаемый результат: изменение в CRM выполняется сразу (`UPDATE 1`), слот `active` = `f`, `wal_status` = `reserved`. После запуска Kafka Connect коннектор снова RUNNING без повторной регистрации (конфигурация хранится в Kafka), в реплике `Prothetic Two (renamed)`: изменение, сделанное во время остановки, не потеряно.
