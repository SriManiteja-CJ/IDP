"""OAuth2 resource-server helpers: RS256 JWT verification against the auth-service JWKS,
scope / role checks, and a client-credentials token provider for service-to-service calls.

Roles (BRD 5.8): admin, approver, reviewer, sdf_author. Approvers are scoped to the
services listed in the ``services`` claim ("*" = all).
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Iterable

import httpx
import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .config import BaseServiceSettings

log = logging.getLogger("idp.security")
bearer = HTTPBearer(auto_error=False)

ROLE_ADMIN = "admin"
ROLE_APPROVER = "approver"
ROLE_REVIEWER = "reviewer"
ROLE_SDF_AUTHOR = "sdf_author"
ALL_ROLES = (ROLE_ADMIN, ROLE_APPROVER, ROLE_REVIEWER, ROLE_SDF_AUTHOR)


@dataclass
class Principal:
    sub: str
    token_type: str  # "user" | "service"
    client_id: str = ""
    name: str = ""
    email: str = ""
    roles: list[str] = field(default_factory=list)
    scopes: list[str] = field(default_factory=list)
    services: list[str] = field(default_factory=list)
    departments: list[str] = field(default_factory=list)
    auth_source: str = ""
    raw: dict = field(default_factory=dict)

    @property
    def is_admin(self) -> bool:
        return ROLE_ADMIN in self.roles

    def has_scope(self, scope: str) -> bool:
        if "*" in self.scopes or scope in self.scopes:
            return True
        prefix = scope.split(":")[0]
        return f"{prefix}:*" in self.scopes

    def can_act_on_service(self, service_id: str) -> bool:
        if self.is_admin or self.token_type == "service":
            return True
        from fnmatch import fnmatchcase

        return any(s == "*" or s == service_id or fnmatchcase(service_id, s) for s in self.services)

    def actor(self) -> str:
        return self.name or self.client_id or self.sub


SYSTEM_PRINCIPAL = Principal(sub="system", token_type="service", client_id="system", roles=[ROLE_ADMIN], scopes=["*"], services=["*"])


class JWKSCache:
    def __init__(self, url: str, ttl: int = 300) -> None:
        self.url = url
        self.ttl = ttl
        self._keys: dict[str, object] = {}
        self._fetched = 0.0
        self._lock = asyncio.Lock()

    async def get_key(self, kid: str):
        if kid in self._keys and time.time() - self._fetched < self.ttl:
            return self._keys[kid]
        async with self._lock:
            if kid in self._keys and time.time() - self._fetched < self.ttl:
                return self._keys[kid]
            async with httpx.AsyncClient(timeout=5) as c:
                r = await c.get(self.url)
                r.raise_for_status()
                jwks = r.json()
            keys = {}
            for k in jwks.get("keys", []):
                keys[k["kid"]] = jwt.PyJWK(k).key
            self._keys = keys
            self._fetched = time.time()
        if kid not in self._keys:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "unknown signing key")
        return self._keys[kid]


class TokenVerifier:
    def __init__(self, settings: BaseServiceSettings) -> None:
        self.settings = settings
        self.jwks = JWKSCache(settings.auth_jwks_url)

    async def verify(self, token: str) -> Principal:
        try:
            header = jwt.get_unverified_header(token)
            key = await self.jwks.get_key(header.get("kid", ""))
            claims = jwt.decode(
                token,
                key=key,
                algorithms=["RS256"],
                audience=self.settings.auth_audience,
                issuer=self.settings.auth_issuer,
                options={"require": ["exp", "iat", "sub"]},
            )
        except HTTPException:
            raise
        except jwt.ExpiredSignatureError:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "token expired", headers={"WWW-Authenticate": "Bearer"})
        except Exception as e:  # noqa: BLE001
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, f"invalid token: {e}", headers={"WWW-Authenticate": "Bearer"})
        return principal_from_claims(claims)


def principal_from_claims(claims: dict) -> Principal:
    scopes = claims.get("scope", "")
    return Principal(
        sub=claims["sub"],
        token_type=claims.get("token_type", "user"),
        client_id=claims.get("client_id", claims.get("azp", "")),
        name=claims.get("name", ""),
        email=claims.get("email", ""),
        roles=list(claims.get("roles", [])),
        scopes=scopes.split() if isinstance(scopes, str) else list(scopes),
        services=list(claims.get("services", [])),
        departments=list(claims.get("departments", [])),
        auth_source=claims.get("auth_source", ""),
        raw=claims,
    )


def make_auth_dependency(get_verifier, get_settings):
    """Factory returning ``require(scopes=..., roles=...)`` dependency builder bound to a service."""

    def require(scopes: Iterable[str] = (), roles: Iterable[str] = (), any_role: bool = True):
        scopes = tuple(scopes)
        roles = tuple(roles)

        async def dep(request: Request, cred: HTTPAuthorizationCredentials | None = Depends(bearer)) -> Principal:
            settings = get_settings()
            if settings.auth_disabled:
                p = SYSTEM_PRINCIPAL
            else:
                token = cred.credentials if cred else request.query_params.get("access_token")
                if not token:
                    raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing bearer token", headers={"WWW-Authenticate": "Bearer"})
                p = await get_verifier().verify(token)
            if p.token_type == "service":
                missing = [s for s in scopes if not p.has_scope(s)]
                if missing:
                    raise HTTPException(status.HTTP_403_FORBIDDEN, f"missing scope(s): {' '.join(missing)}")
            elif roles and not p.is_admin:
                ok = any(r in p.roles for r in roles) if any_role else all(r in p.roles for r in roles)
                if not ok:
                    raise HTTPException(status.HTTP_403_FORBIDDEN, f"requires role: {' | '.join(roles)}")
            request.state.principal = p
            return p

        return dep

    return require


class ServiceTokenProvider:
    """OAuth2 client-credentials grant with in-memory caching (refresh 60 s before expiry)."""

    def __init__(self, token_url: str, client_id: str, client_secret: str, scope: str = "") -> None:
        self.token_url = token_url
        self.client_id = client_id
        self.client_secret = client_secret
        self.scope = scope
        self._token = ""
        self._exp = 0.0
        self._lock = asyncio.Lock()

    async def token(self) -> str:
        if self._token and time.time() < self._exp - 60:
            return self._token
        async with self._lock:
            if self._token and time.time() < self._exp - 60:
                return self._token
            data = {"grant_type": "client_credentials"}
            if self.scope:
                data["scope"] = self.scope
            async with httpx.AsyncClient(timeout=10) as c:
                r = await c.post(self.token_url, data=data, auth=(self.client_id, self.client_secret))
            if r.status_code != 200:
                raise RuntimeError(f"token request failed: {r.status_code} {r.text[:200]}")
            body = r.json()
            self._token = body["access_token"]
            self._exp = time.time() + int(body.get("expires_in", 900))
            return self._token
