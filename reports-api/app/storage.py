"""Готовые отчеты в объектном хранилище с S3 API (MinIO, Ceph).

Ключ объекта: <токен пользователя>/<версия витрины>/<начало>_<конец>.json.

- Токен пользователя - HMAC от логина: логин не попадает в ключ, ссылку и журналы CDN,
  а ключ чужого отчета нельзя вычислить без секрета. Все отчеты пользователя лежат
  под одним префиксом, их легко найти и удалить.
- Версия витрины меняется после каждой сборки DAG, поэтому объект никогда
  не перезаписывается: новые данные получают новый ключ, а значит и новый адрес в CDN.
- Период - запрошенный период после подстановки значений по умолчанию.
"""

import hashlib
import hmac
import io
from datetime import date
from urllib.parse import urlparse

import urllib3
from minio import Minio
from minio.error import S3Error

NOT_FOUND_CODES = {"NoSuchKey", "NoSuchObject", "ResourceNotFound"}


class ObjectStorageUnavailable(Exception):
    """Хранилище отчетов недоступно или отклонило запрос: ответ 503."""


def user_token(secret: str, username: str) -> str:
    return hmac.new(secret.encode(), f"user:{username}".encode(), hashlib.sha256).hexdigest()[:32]


def report_key(secret: str, username: str, version: str, date_from: date, date_to: date) -> str:
    return f"{user_token(secret, username)}/{version}/{date_from.isoformat()}_{date_to.isoformat()}.json"


class S3Reports:
    def __init__(self, endpoint_url: str, access_key: str, secret_key: str, bucket: str):
        parsed = urlparse(endpoint_url)
        # Короткие таймауты: при недоступном хранилище пользователь сразу получает 503.
        http = urllib3.PoolManager(
            timeout=urllib3.Timeout(connect=3, read=10),
            retries=urllib3.Retry(total=2, backoff_factor=0.2, status_forcelist=[500, 502, 503, 504]),
        )
        # Регион задан явно, иначе клиент перед первым запросом запрашивает расположение бакета.
        self._client = Minio(parsed.netloc, access_key=access_key, secret_key=secret_key,
                             secure=parsed.scheme == "https", region="us-east-1", http_client=http)
        self._bucket = bucket

    def exists(self, key: str) -> bool:
        try:
            self._client.stat_object(self._bucket, key)
            return True
        except S3Error as exc:
            if exc.code in NOT_FOUND_CODES:
                return False
            raise ObjectStorageUnavailable(f"{exc.code}: {exc.message}") from exc
        except Exception as exc:
            raise ObjectStorageUnavailable(str(exc)) from exc

    def put(self, key: str, body: bytes) -> None:
        try:
            self._client.put_object(self._bucket, key, io.BytesIO(body), len(body),
                                    content_type="application/json; charset=utf-8")
        except Exception as exc:
            raise ObjectStorageUnavailable(str(exc)) from exc
