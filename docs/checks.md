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
- `airflow/tests/` - срез CRM без контактов, загрузка телеметрии за сутки UTC порциями и повторно без дублей, остановка при расхождении числа строк, отметка суток только после сборки витрины, расписание и порядок задач DAG.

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

Веб-интерфейс: http://localhost:8081 (admin / admin), DAG `reports_mart` активен, в Graph три задачи: `load_crm_snapshot` и `load_telemetry` перед `build_mart`. В логе `build_mart` строка `Returned value was: 5` для суток с телеметрией.

### 4. Витрина в ClickHouse

Запросы выполняются от пользователя reports-api.

```bash
CH="curl -s -u reports_api:reports_api_password http://localhost:8123/ --data-binary"
$CH "SELECT report_date, rows_count FROM reports.mart_loaded_days FINAL ORDER BY report_date FORMAT PrettyCompact"
$CH "SELECT username, prosthesis_serial, report_date, events_count, round(avg_response_ms, 1) AS avg_ms, slow_events_count FROM reports.user_prosthesis_daily FINAL WHERE username = 'prothetic1' ORDER BY report_date DESC, prosthesis_serial LIMIT 4 FORMAT PrettyCompact"
$CH "SELECT count() FROM reports.crm_customers"
```

Ожидаемый результат: в `mart_loaded_days` сутки с даты начала до вчерашних, для суток с телеметрией `rows_count` 5. У `prothetic1` строки по `BP-0001` и `BP-0002`, по 288 событий за полные сутки. Последний запрос завершается ошибкой `Code: 497` (ACCESS_DENIED): срез CRM пользователю reports-api недоступен.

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

Ожидаемый результат: строки `report for prothetic1: <from>..<to>, <N> rows`.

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
