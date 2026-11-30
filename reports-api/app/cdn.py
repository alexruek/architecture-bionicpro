"""Подписанные ссылки на отчеты в CDN.

Отчет содержит персональные данные, поэтому CDN отдает его только по ссылке,
подписанной reports-api. Подпись проверяет модуль secure_link Nginx:

    md5 = base64url(MD5("<expires><путь> <секрет>")), без "=" в конце

Параметры md5 и expires не входят в ключ кеша CDN: разные ссылки на один отчет
обслуживаются одной записью кеша.
"""

import base64
import hashlib
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import urlparse


@dataclass(frozen=True)
class SignedLink:
    url: str
    expires: int

    @property
    def expires_at(self) -> str:
        return datetime.fromtimestamp(self.expires, timezone.utc).isoformat(timespec="seconds")


def secure_link_hash(path: str, expires: int, secret: str) -> str:
    digest = hashlib.md5(f"{expires}{path} {secret}".encode()).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


class LinkSigner:
    def __init__(self, public_url: str, secret: str, ttl_seconds: int, clock=time.time):
        parsed = urlparse(public_url)
        self._origin = f"{parsed.scheme}://{parsed.netloc}"
        self._prefix = parsed.path.rstrip("/")
        self._secret = secret
        self._ttl = ttl_seconds
        self._clock = clock

    def sign(self, key: str) -> SignedLink:
        path = f"{self._prefix}/{key}"
        expires = int(self._clock()) + self._ttl
        token = secure_link_hash(path, expires, self._secret)
        return SignedLink(f"{self._origin}{path}?md5={token}&expires={expires}", expires)
