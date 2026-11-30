"""Проверка access_token Keycloak, который bionicpro-auth передает в заголовке Authorization."""

from dataclasses import dataclass

import jwt

from .config import Settings


class AuthError(Exception):
    """Токен отсутствует или недействителен: ответ 401."""


class KeysUnavailable(Exception):
    """Ключи подписи Keycloak недоступны: ответ 503."""


@dataclass(frozen=True)
class Principal:
    subject: str
    username: str
    roles: frozenset[str]


class TokenVerifier:
    def __init__(self, settings: Settings, jwks_client=None):
        self._s = settings
        # PyJWKClient кеширует ключи и перечитывает JWKS, если пришел токен с новым kid.
        self._jwks = jwks_client or jwt.PyJWKClient(settings.jwks_uri, cache_keys=True, lifespan=3600)

    def verify(self, authorization: str | None) -> Principal:
        scheme, _, token = (authorization or "").partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise AuthError("bearer token is required")
        try:
            key = self._jwks.get_signing_key_from_jwt(token)
            claims = jwt.decode(
                token,
                key=key.key,
                algorithms=["RS256"],
                audience=self._s.token_audience,
                issuer=self._s.issuer,
                options={"require": ["exp", "iat", "sub", "aud", "iss"]},
                leeway=10,
            )
        except jwt.PyJWKClientConnectionError as exc:
            raise KeysUnavailable(str(exc)) from exc
        except jwt.PyJWTError as exc:
            raise AuthError(f"invalid token: {exc}") from exc
        # Токен должен быть выдан клиенту bionicpro-auth, а не любому клиенту realm.
        if claims.get("azp") != self._s.authorized_party:
            raise AuthError("token was issued to another client")
        username = claims.get("preferred_username")
        if not username:
            raise AuthError("token has no preferred_username")
        roles = frozenset(claims.get("realm_access", {}).get("roles", []))
        return Principal(subject=claims["sub"], username=username, roles=roles)
