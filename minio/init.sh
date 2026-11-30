#!/bin/sh
# Настройка MinIO для отчетов. Выполняется контейнером minio-init при каждом запуске стенда,
# все шаги идемпотентны.
#
# - бакет отчетов;
# - анонимное чтение объектов без листинга бакета: так читает CDN (Nginx) из внутренней сети,
#   ключи объектов не угадываются без секрета, порт S3 API наружу не публикуется;
# - lifecycle-правило удаляет отчеты устаревших версий данных;
# - пользователь reports-api с правами только на чтение и запись объектов этого бакета.
set -eu

mc alias set local "$MINIO_URL" "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD"
mc ready local

mc mb --ignore-existing "local/$REPORTS_BUCKET"
mc anonymous set-json /init/cdn-read-policy.json "local/$REPORTS_BUCKET"
mc ilm rule import "local/$REPORTS_BUCKET" < /init/lifecycle.json

mc admin policy create local reports-api-rw /init/reports-api-policy.json
mc admin user add local "$REPORTS_API_ACCESS_KEY" "$REPORTS_API_SECRET_KEY"
mc admin policy attach local reports-api-rw --user "$REPORTS_API_ACCESS_KEY"

echo "minio is ready: bucket $REPORTS_BUCKET"
