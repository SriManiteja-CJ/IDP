"""auth-service - OAuth 2.0 authorization server for the UAQ IDP platform.

Grants: client_credentials (Digital UAQ portal, internal services), authorization_code + PKCE
(dashboard SPA), refresh_token, and password (CLI/tests, disabled by default).
Identity sources: local accounts and enterprise LDAP / Active Directory (optional).
Discovery: /.well-known/openid-configuration, /.well-known/jwks.json
"""
from __future__ import annotations

import time
import urllib.parse
from pathlib import Path

import jwt
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from idp_common.audit import AuditLog
from idp_common.security import Principal, TokenVerifier, principal_from_claims
from idp_common.service import ServiceRuntime, create_app

from . import crypto
from .config import settings
from .core import Authenticator, AuthError, KeyStore, TokenService, bootstrap, get_settings_value, ldap_defaults
from .login_page import render_login

S = settings()
rt = ServiceRuntime(S, migrations_dir=Path(__file__).resolve().parents[1] / "migrations")
keys = KeyStore(rt.db, S)
tokens = TokenService(rt.db, keys, S)
authn = Authenticator(rt.db, S)
audit = AuditLog(rt.db, S.service_name)


class LocalVerifier(TokenVerifier):
    """The authorization server validates its own tokens without an HTTP round trip."""

    async def verify(self, token: str) -> Principal:
        try:
            hdr = jwt.get_unverified_header(token)
            jwks = await keys.jwks()
            jwk = next((k for k in jwks["keys"] if k["kid"] == hdr.get("kid")), None)
            if not jwk:
                raise HTTPException(401, "unknown signing key")
            claims = jwt.decode(token, jwt.PyJWK(jwk).key, algorithms=["RS256"], audience=S.auth_audience, issuer=S.public_issuer)
        except HTTPException:
            raise
        except Exception as e:  # noqa: BLE001
            raise HTTPException(401, f"invalid token: {e}")
        if await rt.db.fetch_one("SELECT 1 FROM revoked_jti WHERE jti=:j", {"j": claims.get("jti")}):
            raise HTTPException(401, "token revoked")
        return principal_from_claims(claims)


rt.verifier = LocalVerifier(S)
require = rt.require
oauth = APIRouter(tags=["oauth2"])
admin = APIRouter(prefix="/v1", tags=["administration"])


def oauth_error(error: str, desc: str, status: int = 400) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": error, "error_description": desc},
                        headers={"Cache-Control": "no-store"})


async def authenticate_client(request: Request, client_id: str | None, client_secret: str | None) -> dict:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("basic "):
        import base64

        try:
            cid, _, sec = base64.b64decode(auth[6:]).decode().partition(":")
            client_id, client_secret = urllib.parse.unquote(cid), urllib.parse.unquote(sec)
        except Exception:  # noqa: BLE001
            raise HTTPException(401, "invalid basic auth")
    if not client_id:
        raise HTTPException(401, "client authentication required")
    c = await rt.db.fetch_one("SELECT * FROM clients WHERE client_id=:c AND active", {"c": client_id})
    if not c:
        raise HTTPException(401, "unknown client")
    if c["client_type"] == "confidential" and not crypto.verify_password(client_secret or "", c["secret_hash"]):
        raise HTTPException(401, "invalid client credentials")
    await rt.db.execute("UPDATE clients SET last_used_at=now() WHERE client_id=:c", {"c": client_id})
    return c


# --------------------------------------------------------------------------- discovery
@oauth.get("/.well-known/openid-configuration")
async def discovery():
    base = S.public_base_url.rstrip("/")
    return {
        "issuer": S.public_issuer,
        "authorization_endpoint": f"{base}/oauth2/authorize",
        "token_endpoint": f"{base}/oauth2/token",
        "userinfo_endpoint": f"{base}/oauth2/userinfo",
        "jwks_uri": f"{base}/.well-known/jwks.json",
        "revocation_endpoint": f"{base}/oauth2/revoke",
        "introspection_endpoint": f"{base}/oauth2/introspect",
        "grant_types_supported": ["authorization_code", "client_credentials", "refresh_token"] + (["password"] if S.allow_password_grant else []),
        "response_types_supported": ["code"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["client_secret_basic", "client_secret_post", "none"],
        "id_token_signing_alg_values_supported": ["RS256"],
        "subject_types_supported": ["public"],
        "scopes_supported": ["openid", "idp.applications:write", "idp.applications:read", "idp.decisions:read",
                             "docintel:analyze", "sdf:read", "sdf:write", "llm:invoke", "registers:read"],
    }


@oauth.get("/.well-known/jwks.json")
async def jwks():
    return JSONResponse(await keys.jwks(), headers={"Cache-Control": "public, max-age=300"})


@oauth.get("/v1/auth/providers")
async def providers():
    return await authn.providers()


# --------------------------------------------------------------------------- authorization code + PKCE
AUTHZ_PARAMS = ("response_type", "client_id", "redirect_uri", "scope", "state", "code_challenge", "code_challenge_method", "nonce")


async def _validate_authz(params: dict) -> dict:
    if params.get("response_type") != "code":
        raise HTTPException(400, "unsupported response_type")
    c = await rt.db.fetch_one("SELECT * FROM clients WHERE client_id=:c AND active", {"c": params.get("client_id")})
    if not c or "authorization_code" not in c["grant_types"]:
        raise HTTPException(400, "unknown client or grant not allowed")
    if params.get("redirect_uri") not in c["redirect_uris"]:
        raise HTTPException(400, "redirect_uri not registered for client")
    if c["client_type"] == "public" and not params.get("code_challenge"):
        raise HTTPException(400, "PKCE code_challenge required for public clients")
    return c


@oauth.get("/oauth2/authorize", response_class=HTMLResponse)
async def authorize_form(request: Request):
    params = {k: request.query_params.get(k) for k in AUTHZ_PARAMS}
    await _validate_authz(params)
    return HTMLResponse(render_login(params, await authn.providers(), base=_base(request)))


def _base(request: Request) -> str:
    return request.headers.get("x-forwarded-prefix", "")


@oauth.post("/oauth2/authorize")
async def authorize_submit(request: Request):
    form = dict(await request.form())
    params = {k: form.get(k) for k in AUTHZ_PARAMS}
    await _validate_authz(params)
    ip = AuditLog.ip_of(request)
    try:
        user = await authn.authenticate(form.get("username", ""), form.get("password", ""), form.get("provider", "local"),
                                        ip=ip, client_id=params["client_id"])
    except AuthError as e:
        return HTMLResponse(render_login(params, await authn.providers(), error=str(e), base=_base(request)), status_code=401)
    code = crypto.random_token(24)
    await rt.db.execute(
        "INSERT INTO auth_codes(code, client_id, user_id, redirect_uri, scope, code_challenge, challenge_method, nonce, expires_at) "
        "VALUES (:code,:c,:u,:r,:s,:cc,:cm,:n, now() + make_interval(secs => :ttl))",
        {"code": code, "c": params["client_id"], "u": user["id"], "r": params["redirect_uri"], "s": params.get("scope") or "",
         "cc": params.get("code_challenge"), "cm": params.get("code_challenge_method"), "n": params.get("nonce"), "ttl": S.code_ttl_s})
    await audit.record(user["username"], "auth.login", "user", str(user["id"]),
                       {"provider": form.get("provider", "local"), "client_id": params["client_id"]}, ip=ip)
    q = {"code": code}
    if params.get("state"):
        q["state"] = params["state"]
    sep = "&" if "?" in params["redirect_uri"] else "?"
    return RedirectResponse(params["redirect_uri"] + sep + urllib.parse.urlencode(q), status_code=302)


# --------------------------------------------------------------------------- token endpoint
@oauth.post("/oauth2/token")
async def token(request: Request):
    form = dict(await request.form())
    grant = form.get("grant_type")
    try:
        client = await authenticate_client(request, form.get("client_id"), form.get("client_secret"))
    except HTTPException as e:
        return oauth_error("invalid_client", e.detail, 401)
    if grant not in client["grant_types"]:
        return oauth_error("unauthorized_client", f"grant {grant} not allowed for client")

    if grant == "client_credentials":
        requested = (form.get("scope") or "").split()
        allowed = list(client["scopes"])
        # RFC 6749 3.3: the server may issue a narrower scope than requested
        scope = [s for s in requested if s in allowed] if requested else allowed
        if requested and not scope:
            return oauth_error("invalid_scope", "none of the requested scopes is registered for this client")
        at = await tokens.issue(sub=client["client_id"], token_type="service", client_id=client["client_id"], scope=scope,
                                ttl=client["token_ttl_s"], extra={"name": client["name"], "roles": list(client["roles"])})
        return JSONResponse({"access_token": at, "token_type": "Bearer", "expires_in": client["token_ttl_s"], "scope": " ".join(scope)},
                            headers={"Cache-Control": "no-store"})

    if grant == "authorization_code":
        row = await rt.db.fetch_one(
            "UPDATE auth_codes SET used=true WHERE code=:c AND NOT used AND expires_at > now() RETURNING *", {"c": form.get("code")})
        if not row or row["client_id"] != client["client_id"]:
            return oauth_error("invalid_grant", "code invalid, expired or already used")
        if row["redirect_uri"] != form.get("redirect_uri"):
            return oauth_error("invalid_grant", "redirect_uri mismatch")
        if row["code_challenge"] and not crypto.pkce_ok(form.get("code_verifier", ""), row["code_challenge"], row["challenge_method"]):
            return oauth_error("invalid_grant", "PKCE verification failed")
        user = await rt.db.fetch_one("SELECT * FROM users WHERE id=:id AND active", {"id": row["user_id"]})
        if not user:
            return oauth_error("invalid_grant", "user disabled")
        return JSONResponse(await tokens.issue_user_tokens(user, client["client_id"], row["scope"]), headers={"Cache-Control": "no-store"})

    if grant == "refresh_token":
        h = crypto.sha256(form.get("refresh_token", ""))
        row = await rt.db.fetch_one(
            "UPDATE refresh_tokens SET revoked=true WHERE token_hash=:h AND NOT revoked AND expires_at > now() RETURNING *", {"h": h})
        if not row or row["client_id"] != client["client_id"]:
            return oauth_error("invalid_grant", "refresh token invalid or expired")
        user = await rt.db.fetch_one("SELECT * FROM users WHERE id=:id AND active", {"id": row["user_id"]})
        if not user:
            return oauth_error("invalid_grant", "user disabled")
        return JSONResponse(await tokens.issue_user_tokens(user, client["client_id"], row["scope"]), headers={"Cache-Control": "no-store"})

    if grant == "password":
        if not S.allow_password_grant:
            return oauth_error("unsupported_grant_type", "password grant disabled")
        try:
            user = await authn.authenticate(form.get("username", ""), form.get("password", ""), form.get("provider", "local"),
                                            ip=AuditLog.ip_of(request), client_id=client["client_id"])
        except AuthError as e:
            return oauth_error("invalid_grant", str(e))
        return JSONResponse(await tokens.issue_user_tokens(user, client["client_id"]), headers={"Cache-Control": "no-store"})

    return oauth_error("unsupported_grant_type", f"{grant} not supported")


@oauth.post("/oauth2/introspect")
async def introspect(request: Request):
    form = dict(await request.form())
    try:
        await authenticate_client(request, form.get("client_id"), form.get("client_secret"))
    except HTTPException as e:
        return oauth_error("invalid_client", e.detail, 401)
    try:
        p = await rt.verifier.verify(form.get("token", ""))
    except HTTPException:
        return {"active": False}
    return {"active": True, **p.raw}


@oauth.post("/oauth2/revoke")
async def revoke(request: Request):
    form = dict(await request.form())
    tok = form.get("token", "")
    await rt.db.execute("UPDATE refresh_tokens SET revoked=true WHERE token_hash=:h", {"h": crypto.sha256(tok)})
    try:
        claims = jwt.decode(tok, options={"verify_signature": False})
        await rt.db.execute("INSERT INTO revoked_jti(jti, expires_at) VALUES (:j, to_timestamp(:e)) ON CONFLICT DO NOTHING",
                            {"j": claims.get("jti"), "e": claims.get("exp", time.time())})
    except Exception:  # noqa: BLE001
        pass
    return JSONResponse({}, status_code=200)


@oauth.get("/oauth2/userinfo")
async def userinfo(p: Principal = Depends(require())):
    return {k: p.raw.get(k) for k in ("sub", "name", "name_ar", "email", "preferred_username", "roles", "services", "departments", "auth_source")}


# --------------------------------------------------------------------------- administration
class UserIn(BaseModel):
    username: str
    email: str | None = None
    display_name: str | None = None
    display_name_ar: str | None = None
    password: str | None = None
    auth_source: str = "local"
    roles: list[str] = Field(default_factory=lambda: ["reviewer"])
    services: list[str] = Field(default_factory=list)
    departments: list[str] = Field(default_factory=list)
    active: bool = True


USER_COLS = "id, username, email, display_name, display_name_ar, auth_source, roles, services, departments, active, last_login_at, created_at, locked_until"


@admin.get("/me")
async def me(p: Principal = Depends(require())):
    return {"sub": p.sub, "name": p.name, "email": p.email, "roles": p.roles, "services": p.services,
            "departments": p.departments, "auth_source": p.auth_source, "token_type": p.token_type, "scopes": p.scopes}


@admin.get("/users")
async def list_users(_: Principal = Depends(require(roles=["admin"]))):
    return await rt.db.fetch_all(f"SELECT {USER_COLS} FROM users ORDER BY username")


@admin.post("/users", status_code=201)
async def create_user(body: UserIn, request: Request, p: Principal = Depends(require(roles=["admin"]))):
    if body.auth_source == "local" and not body.password:
        raise HTTPException(422, "password required for local accounts")
    if body.password and len(body.password) < 8:
        raise HTTPException(422, "password must be at least 8 characters")
    try:
        row = await rt.db.fetch_one(
            f"INSERT INTO users(username, email, display_name, display_name_ar, password_hash, auth_source, roles, services, departments, active) "
            f"VALUES (:u,:e,:n,:na,:ph,:src,:r,:s,:d,:a) RETURNING {USER_COLS}",
            {"u": body.username, "e": body.email, "n": body.display_name, "na": body.display_name_ar,
             "ph": crypto.hash_password(body.password) if body.password else None, "src": body.auth_source, "r": body.roles,
             "s": body.services, "d": body.departments, "a": body.active})
    except Exception as e:  # noqa: BLE001
        raise HTTPException(409, f"cannot create user: {e.__class__.__name__}")
    await audit.record(p.actor(), "user.create", "user", str(row["id"]), {"username": body.username, "roles": body.roles}, ip=AuditLog.ip_of(request))
    return row


@admin.put("/users/{user_id}")
async def update_user(user_id: str, body: UserIn, request: Request, p: Principal = Depends(require(roles=["admin"]))):
    row = await rt.db.fetch_one(
        f"UPDATE users SET email=:e, display_name=:n, display_name_ar=:na, roles=:r, services=:s, departments=:d, active=:a, "
        f"password_hash = COALESCE(:ph, password_hash), failed_attempts=0, locked_until=NULL, updated_at=now() "
        f"WHERE id=:id RETURNING {USER_COLS}",
        {"e": body.email, "n": body.display_name, "na": body.display_name_ar, "r": body.roles, "s": body.services,
         "d": body.departments, "a": body.active, "ph": crypto.hash_password(body.password) if body.password else None, "id": user_id})
    if not row:
        raise HTTPException(404, "user not found")
    await audit.record(p.actor(), "user.update", "user", user_id, {"roles": body.roles, "services": body.services, "active": body.active},
                       ip=AuditLog.ip_of(request))
    return row


class ClientIn(BaseModel):
    client_id: str
    name: str
    client_type: str = "confidential"
    grant_types: list[str] = Field(default_factory=lambda: ["client_credentials"])
    scopes: list[str] = Field(default_factory=list)
    redirect_uris: list[str] = Field(default_factory=list)
    token_ttl_s: int = 900
    description: str | None = None


CLIENT_COLS = "client_id, name, client_type, grant_types, scopes, redirect_uris, token_ttl_s, active, description, created_at, last_used_at"


@admin.get("/clients")
async def list_clients(_: Principal = Depends(require(roles=["admin"]))):
    return await rt.db.fetch_all(f"SELECT {CLIENT_COLS} FROM clients ORDER BY client_id")


@admin.post("/clients", status_code=201)
async def create_client(body: ClientIn, request: Request, p: Principal = Depends(require(roles=["admin"]))):
    secret = crypto.random_token(24) if body.client_type == "confidential" else None
    await rt.db.execute(
        "INSERT INTO clients(client_id, name, secret_hash, client_type, grant_types, scopes, redirect_uris, token_ttl_s, description) "
        "VALUES (:c,:n,:h,:t,:g,:s,:r,:ttl,:d)",
        {"c": body.client_id, "n": body.name, "h": crypto.hash_password(secret) if secret else None, "t": body.client_type,
         "g": body.grant_types, "s": body.scopes, "r": body.redirect_uris, "ttl": body.token_ttl_s, "d": body.description})
    await audit.record(p.actor(), "client.create", "client", body.client_id, {"scopes": body.scopes}, ip=AuditLog.ip_of(request))
    return {"client_id": body.client_id, "client_secret": secret, "note": "store the secret now; it is not shown again"}


@admin.post("/clients/{client_id}/rotate-secret")
async def rotate_secret(client_id: str, request: Request, p: Principal = Depends(require(roles=["admin"]))):
    secret = crypto.random_token(24)
    n = await rt.db.execute("UPDATE clients SET secret_hash=:h WHERE client_id=:c AND client_type='confidential'",
                            {"h": crypto.hash_password(secret), "c": client_id})
    if not n:
        raise HTTPException(404, "confidential client not found")
    await audit.record(p.actor(), "client.rotate_secret", "client", client_id, {}, ip=AuditLog.ip_of(request))
    return {"client_id": client_id, "client_secret": secret}


@admin.post("/clients/{client_id}/active")
async def set_client_active(client_id: str, active: bool, request: Request, p: Principal = Depends(require(roles=["admin"]))):
    await rt.db.execute("UPDATE clients SET active=:a WHERE client_id=:c", {"a": active, "c": client_id})
    await audit.record(p.actor(), "client.set_active", "client", client_id, {"active": active}, ip=AuditLog.ip_of(request))
    return {"client_id": client_id, "active": active}


@admin.get("/settings/ldap")
async def get_ldap(_: Principal = Depends(require(roles=["admin"]))):
    cfg = await get_settings_value(rt.db, "ldap", ldap_defaults(S))
    return {**cfg, "bind_password": "********" if cfg.get("bind_password") else ""}


@admin.put("/settings/ldap")
async def put_ldap(body: dict, request: Request, p: Principal = Depends(require(roles=["admin"]))):
    cur = await get_settings_value(rt.db, "ldap", ldap_defaults(S))
    if body.get("bind_password") in (None, "", "********"):
        body["bind_password"] = cur.get("bind_password")
    merged = {**cur, **body}
    await rt.db.execute(
        "INSERT INTO settings(key, value, updated_by) VALUES ('ldap', CAST(:v AS jsonb), :u) "
        "ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()",
        {"v": merged, "u": p.actor()})
    await audit.record(p.actor(), "settings.ldap.update", "settings", "ldap",
                       {k: v for k, v in merged.items() if k != "bind_password"}, ip=AuditLog.ip_of(request))
    return {"ok": True}


@admin.post("/settings/ldap/test")
async def test_ldap(body: dict, _: Principal = Depends(require(roles=["admin"]))):
    cfg = await get_settings_value(rt.db, "ldap", ldap_defaults(S))
    cfg.update({k: v for k, v in (body.get("config") or {}).items() if v not in (None, "", "********")})
    return await authn.test_ldap(cfg, body.get("username"), body.get("password"))


@admin.get("/login-events")
async def login_events(limit: int = 200, _: Principal = Depends(require(roles=["admin"]))):
    return await rt.db.fetch_all("SELECT * FROM login_events ORDER BY ts DESC LIMIT :l", {"l": min(limit, 1000)})


@admin.post("/keys/rotate")
async def rotate_keys(request: Request, p: Principal = Depends(require(roles=["admin"]))):
    kid = await keys.rotate()
    await audit.record(p.actor(), "keys.rotate", "signing_key", kid, {}, ip=AuditLog.ip_of(request))
    return {"kid": kid}


async def _startup() -> None:
    await audit.init()
    await keys.ensure()
    await bootstrap(rt.db, S)


app = create_app(rt, "UAQ IDP · Auth Service (OAuth 2.0)", routers=[oauth, admin], on_startup=[_startup], description=__doc__ or "")
