#!/bin/sh
# Регистрирует коннектор Debezium в Kafka Connect и ждет запуска его задачи.
# PUT /connectors/<имя>/config создает коннектор или обновляет конфигурацию, повторный запуск безопасен.
set -eu

CONFIG=/debezium/crm-connector.json
ATTEMPTS=60
DELAY=5

i=0
until curl -sf "$CONNECT_URL/connectors" > /dev/null; do
    i=$((i + 1))
    if [ "$i" -ge "$ATTEMPTS" ]; then
        echo "kafka connect is not available at $CONNECT_URL"
        exit 1
    fi
    sleep "$DELAY"
done

curl -s --fail-with-body -X PUT -H "Content-Type: application/json" \
    --data @"$CONFIG" "$CONNECT_URL/connectors/$CONNECTOR_NAME/config"
echo

# Состояние RUNNING должно быть и у коннектора, и у его единственной задачи.
i=0
while true; do
    status=$(curl -sf "$CONNECT_URL/connectors/$CONNECTOR_NAME/status" || true)
    if echo "$status" | grep -q '"FAILED"'; then
        echo "connector $CONNECTOR_NAME failed: $status"
        exit 1
    fi
    if [ "$(echo "$status" | grep -o '"state":"RUNNING"' | wc -l)" -eq 2 ]; then
        echo "connector $CONNECTOR_NAME is running"
        exit 0
    fi
    i=$((i + 1))
    if [ "$i" -ge "$ATTEMPTS" ]; then
        echo "connector $CONNECTOR_NAME did not start: $status"
        exit 1
    fi
    sleep "$DELAY"
done
