"""Authorization-server core: signing keys, token issuance, local and LDAP authentication, bootstrap seed."""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
import os
import re
import secrets
import time

import jwt

from idp_common.db import Database

from . import crypto
from .config import Settings

log = logging.getLogger("auth.core")

ROLE_SCOPES = {
    "admin": ["*"],
    "approver": ["idp.applications:read", "idp.decisions:read", "idp.officer:act", "sdf:read", "docintel:analyze"],
    "reviewer": ["idp.applications:read", "idp.decisions:read", "sdf:read"],
    "sdf_author": ["sdf:read", "sdf:write", "idp.applications:read", "docintel:analyze"],
}

SERVICE_CLIENTS = [
    ("digital-uaq-portal", "Digital Umm Al Quwain portal / app / WhatsApp", ["client_credentials"],
     ["idp.applications:write", "idp.applications:read", "idp.decisions:read", "docintel:analyze"]),
    ("svc-adjudication", "Adjudication service (internal)", ["client_credentials"],
     ["sdf:read", "docintel:analyze", "llm:invoke", "registers:read", "idp.decisions:read", "adjudication:internal"]),
    ("svc-docintel", "Document intelligence service (internal)", ["client_credentials"], ["sdf:read", "llm:invoke", "registers:read"]),
    ("svc-sdf-registry", "SDF registry (internal)", ["client_credentials"], ["llm:invoke", "sdf:read"]),
    ("svc-integration", "Integration adapter (internal)", ["client_credentials"], ["idp.decisions:read"]),
]


class KeyStore:
    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.s = settings
        self._active: tuple[str, object] | None = None
        self._loaded_at = 0.0

    async def ensure(self) -> None:
        row = await self.db.fetch_one("SELECT kid FROM signing_keys WHERE active ORDER BY created_at DESC LIMIT 1")
        if not row:
            await self.rotate()

    async def rotate(self) -> str:
        kid, pem, jwk = crypto.new_rsa_key()
        async with self.db.begin() as c:
            await self.db.execute("UPDATE signing_keys SET active=false, retired_at=now() WHERE active", conn=c)
            await self.db.execute(
                "INSERT INTO signing_keys(kid, private_enc, public_jwk) VALUES (:k, :p, CAST(:j AS jsonb))",
                {"k": kid, "p": crypto.encrypt(self.s.key_encryption_secret, pem), "j": jwk}, conn=c)
        self._active = None
        log.info("signing key rotated: %s", kid)
        return kid

    async def active(self) -> tuple[str, object]:
        if self._active and time.time() - self._loaded_at < 60:
            return self._active
        row = await self.db.fetch_one("SELECT kid, private_enc FROM signing_keys WHERE active ORDER BY created_at DESC LIMIT 1")
        if not row:
            await self.rotate()
            row = await self.db.fetch_one("SELECT kid, private_enc FROM signing_keys WHERE active ORDER BY created_at DESC LIMIT 1")
        pem = crypto.decrypt(self.s.key_encryption_secret, row["private_enc"])
        from cryptography.hazmat.primitives import serialization

        self._active = (row["kid"], serialization.load_pem_private_key(pem, password=None))
        self._loaded_at = time.time()
        return self._active

    async def jwks(self) -> dict:
        # publish active key + keys retired within the last day (tokens still in flight)
        rows = await self.db.fetch_all(
            "SELECT public_jwk FROM signing_keys WHERE active OR retired_at > now() - interval '1 day' ORDER BY created_at DESC")
        return {"keys": [r["public_jwk"] for r in rows]}


class TokenService:
    def __init__(self, db: Database, keys: KeyStore, settings: Settings) -> None:
        self.db = db
        self.keys = keys
        self.s = settings

    async def issue(self, *, sub: str, token_type: str, client_id: str, scope: list[str], ttl: int, extra: dict) -> str:
        kid, key = await self.keys.active()
        now = int(time.time())
        claims = {
            "iss": self.s.public_issuer,
            "aud": self.s.auth_audience,
            "sub": sub,
            "iat": now,
            "nbf": now - 5,
            "exp": now + ttl,
            "jti": secrets.token_hex(12),
            "token_type": token_type,
            "client_id": client_id,
            "scope": " ".join(scope),
            **extra,
        }
        return jwt.encode(claims, key, algorithm="RS256", headers={"kid": kid})

    async def user_claims(self, user: dict) -> tuple[list[str], dict]:
        scopes: list[str] = []
        for r in user["roles"]:
            for sc in ROLE_SCOPES.get(r, []):
                if sc not in scopes:
                    scopes.append(sc)
        extra = {
            "name": user.get("display_name") or user["username"],
            "name_ar": user.get("display_name_ar"),
            "email": user.get("email"),
            "preferred_username": user["username"],
            "roles": list(user["roles"]),
            "services": list(user.get("services") or []),
            "departments": list(user.get("departments") or []),
            "auth_source": user.get("auth_source", "local"),
        }
        return scopes, extra

    async def issue_user_tokens(self, user: dict, client_id: str, scope: str = "") -> dict:
        scopes, extra = await self.user_claims(user)
        access = await self.issue(sub=str(user["id"]), token_type="user", client_id=client_id, scope=scopes,
                                  ttl=self.s.access_token_ttl_s, extra=extra)
        refresh = crypto.random_token(32)
        await self.db.execute(
            "INSERT INTO refresh_tokens(token_hash, user_id, client_id, scope, expires_at) "
            "VALUES (:h, :u, :c, :s, now() + make_interval(secs => :t))",
            {"h": crypto.sha256(refresh), "u": user["id"], "c": client_id, "s": scope, "t": self.s.refresh_token_ttl_s})
        id_token = await self.issue(sub=str(user["id"]), token_type="id", client_id=client_id, scope=[],
                                    ttl=self.s.access_token_ttl_s, extra={**extra, "aud_client": client_id})
        return {"access_token": access, "token_type": "Bearer", "expires_in": self.s.access_token_ttl_s,
                "refresh_token": refresh, "id_token": id_token, "scope": " ".join(scopes)}


# --------------------------------------------------------------------------- authentication
class AuthError(Exception):
    pass


async def get_settings_value(db: Database, key: str, default: dict) -> dict:
    row = await db.fetch_one("SELECT value FROM settings WHERE key=:k", {"k": key})
    return {**default, **(row["value"] if row else {})}


def ldap_defaults(s: Settings) -> dict:
    role_map = {}
    for part in s.ldap_role_map.split(","):
        if ":" in part:
            g, r = part.rsplit(":", 1)
            role_map[g.strip()] = r.strip()
    return {
        "enabled": s.ldap_enabled, "url": s.ldap_url, "bind_dn": s.ldap_bind_dn, "bind_password": s.ldap_bind_password,
        "base_dn": s.ldap_base_dn, "user_filter": s.ldap_user_filter, "group_attr": s.ldap_group_attr,
        "role_map": role_map, "use_ssl": s.ldap_use_ssl, "default_role": s.ldap_default_role,
        "display_attr": "displayName", "mail_attr": "mail",
    }


def _ldap_authenticate_sync(cfg: dict, username: str, password: str) -> dict:
    from ldap3 import ALL, SUBTREE, Connection, Server
    from ldap3.utils.conv import escape_filter_chars

    server = Server(cfg["url"], use_ssl=cfg.get("use_ssl", False), get_info=ALL, connect_timeout=5)
    svc = Connection(server, user=cfg["bind_dn"], password=cfg["bind_password"], auto_bind=True, receive_timeout=10)
    flt = cfg["user_filter"].format(username=escape_filter_chars(username))
    attrs = [cfg.get("display_attr", "displayName"), cfg.get("mail_attr", "mail"), cfg.get("group_attr", "memberOf"), "cn"]
    svc.search(cfg["base_dn"], flt, SUBTREE, attributes=attrs, size_limit=2)
    if len(svc.entries) != 1:
        svc.unbind()
        raise AuthError("user not found in directory")
    entry = svc.entries[0]
    dn = entry.entry_dn
    groups = [str(g) for g in (entry[cfg["group_attr"]].values if cfg["group_attr"] in entry else [])]
    # groupOfNames fallback (OpenLDAP without memberOf overlay)
    if not groups:
        svc.search(cfg["base_dn"], f"(&(objectClass=groupOfNames)(member={escape_filter_chars(dn)}))", SUBTREE, attributes=["cn"])
        groups = [e.entry_dn for e in svc.entries]
    svc.unbind()
    user_conn = Connection(server, user=dn, password=password)
    if not user_conn.bind():
        raise AuthError("invalid credentials")
    user_conn.unbind()

    def attr(name: str):
        try:
            v = entry[name].value
            return v[0] if isinstance(v, list) else v
        except Exception:  # noqa: BLE001
            return None

    roles = []
    for g in groups:
        for key, role in cfg.get("role_map", {}).items():
            if key.lower() in g.lower() and role not in roles:
                roles.append(role)
    if not roles and cfg.get("default_role"):
        roles = [cfg["default_role"]]
    return {"dn": dn, "display_name": attr(cfg.get("display_attr", "displayName")) or attr("cn") or username,
            "email": attr(cfg.get("mail_attr", "mail")), "roles": roles, "groups": groups}


class Authenticator:
    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.s = settings

    async def providers(self) -> dict:
        ldap = await get_settings_value(self.db, "ldap", ldap_defaults(self.s))
        return {"local": True, "ldap": bool(ldap.get("enabled"))}

    async def authenticate(self, username: str, password: str, source: str = "local", ip: str | None = None,
                           client_id: str | None = None) -> dict:
        username = (username or "").strip()
        try:
            if not username or not password:
                raise AuthError("username and password are required")
            if source == "ldap":
                user = await self._ldap(username, password)
            else:
                user = await self._local(username, password)
            await self.db.execute(
                "UPDATE users SET failed_attempts=0, locked_until=NULL, last_login_at=now() WHERE id=:id", {"id": user["id"]})
            await self._event(username, source, True, None, ip, client_id)
            return user
        except AuthError as e:
            await self._event(username, source, False, str(e), ip, client_id)
            raise

    async def _local(self, username: str, password: str) -> dict:
        u = await self.db.fetch_one("SELECT * FROM users WHERE lower(username)=lower(:u) AND auth_source='local'", {"u": username})
        if not u or not u["active"]:
            crypto.verify_password(password, crypto.hash_password("timing-equaliser"))
            raise AuthError("invalid credentials")
        if u["locked_until"] and u["locked_until"] > dt.datetime.now(dt.timezone.utc):
            raise AuthError("account temporarily locked")
        if not crypto.verify_password(password, u["password_hash"]):
            fails = u["failed_attempts"] + 1
            lock = fails >= self.s.max_failed_logins
            await self.db.execute(
                "UPDATE users SET failed_attempts=:f, locked_until = CASE WHEN :l THEN now() + make_interval(mins => :m) "
                "ELSE locked_until END WHERE id=:id",
                {"f": 0 if lock else fails, "l": lock, "m": self.s.lockout_minutes, "id": u["id"]})
            raise AuthError("account locked after repeated failures" if lock else "invalid credentials")
        return u

    async def _ldap(self, username: str, password: str) -> dict:
        cfg = await get_settings_value(self.db, "ldap", ldap_defaults(self.s))
        if not cfg.get("enabled"):
            raise AuthError("enterprise (LDAP) sign-in is not enabled")
        try:
            info = await asyncio.to_thread(_ldap_authenticate_sync, cfg, username, password)
        except AuthError:
            raise
        except Exception as e:  # noqa: BLE001
            log.warning("ldap error: %s", e)
            raise AuthError("directory unavailable or invalid credentials")
        existing = await self.db.fetch_one("SELECT * FROM users WHERE lower(username)=lower(:u)", {"u": username})
        if existing and existing["auth_source"] != "ldap":
            raise AuthError("username already registered as a local account")
        if existing:
            if not existing["active"]:
                raise AuthError("account disabled")
            # directory is authoritative for roles; service assignments are managed in IDP
            return await self.db.fetch_one(
                "UPDATE users SET display_name=:n, email=:e, roles=:r, ldap_dn=:dn, updated_at=now() WHERE id=:id RETURNING *",
                {"n": info["display_name"], "e": info["email"], "r": info["roles"], "dn": info["dn"], "id": existing["id"]})
        return await self.db.fetch_one(
            "INSERT INTO users(username, email, display_name, auth_source, roles, services, ldap_dn) "
            "VALUES (:u, :e, :n, 'ldap', :r, :s, :dn) RETURNING *",
            {"u": username, "e": info["email"], "n": info["display_name"], "r": info["roles"],
             "s": ["*"] if "admin" in info["roles"] else [], "dn": info["dn"]})

    async def _event(self, username, source, ok, reason, ip, client_id) -> None:
        await self.db.execute(
            "INSERT INTO login_events(username, auth_source, success, reason, ip, client_id) VALUES (:u,:s,:ok,:r,:ip,:c)",
            {"u": username, "s": source, "ok": ok, "r": reason, "ip": ip, "c": client_id})

    async def test_ldap(self, cfg: dict, username: str | None = None, password: str | None = None) -> dict:
        from ldap3 import ALL, Connection, Server

        def _t():
            server = Server(cfg["url"], use_ssl=cfg.get("use_ssl", False), get_info=ALL, connect_timeout=5)
            c = Connection(server, user=cfg["bind_dn"], password=cfg["bind_password"], auto_bind=True)
            c.unbind()
            out = {"bind": "ok"}
            if username and password:
                out["user"] = _ldap_authenticate_sync(cfg, username, password)
            return out

        try:
            return {"ok": True, **(await asyncio.to_thread(_t))}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}


# --------------------------------------------------------------------------- bootstrap
def client_secret_for(client_id: str, default: str) -> str:
    return os.environ.get("CLIENT_SECRET_" + re.sub(r"[^A-Z0-9]", "_", client_id.upper()), default)


async def bootstrap(db: Database, s: Settings) -> None:
    admin = await db.fetch_one("SELECT id FROM users WHERE username=:u", {"u": s.admin_username})
    if not admin:
        await db.execute(
            "INSERT INTO users(username, email, display_name, display_name_ar, password_hash, roles, services, departments) "
            "VALUES (:u, :e, 'Platform Administrator', 'مسؤول المنصة', :p, ARRAY['admin'], ARRAY['*'], ARRAY['*'])",
            {"u": s.admin_username, "e": "admin@uaq.gov.ae", "p": crypto.hash_password(s.admin_password)})
    if s.seed_demo_users:
        demo = [
            ("approver.mun", "Municipality Approver", "معتمد البلدية", ["approver"], ["*"], ["Municipality"]),
            ("approver.ded", "DED Approver", "معتمد التنمية الاقتصادية", ["approver"],
             ["ECO-IBDAA", "ECO-RTN", "ECO-LIC-INQ", "ECO-ISSUE", "ECO-RENEW"], ["DED"]),
            ("approver.tad", "TAD Approver", "معتمد السياحة", ["approver"], ["SR_TAD_*"], ["TAD"]),
            ("reviewer", "Read-only Reviewer", "مراجع", ["reviewer"], ["*"], ["*"]),
            ("sdf.author", "SDF Author", "محرر التعريفات", ["sdf_author"], ["*"], ["*"]),
        ]
        for u, n, na, roles, svcs, deps in demo:
            await db.execute(
                "INSERT INTO users(username, email, display_name, display_name_ar, password_hash, roles, services, departments) "
                "VALUES (:u, :e, :n, :na, :p, :r, :s, :d) ON CONFLICT (username) DO NOTHING",
                {"u": u, "e": f"{u}@uaq.gov.ae", "n": n, "na": na, "p": crypto.hash_password(s.demo_password),
                 "r": roles, "s": svcs, "d": deps})
    for cid, name, grants, scopes in SERVICE_CLIENTS:
        secret = client_secret_for(cid, s.portal_client_secret if cid == "digital-uaq-portal" else s.internal_client_secret)
        await db.execute(
            "INSERT INTO clients(client_id, name, secret_hash, client_type, grant_types, scopes, description) "
            "VALUES (:c, :n, :h, 'confidential', :g, :s, :n) ON CONFLICT (client_id) DO UPDATE SET scopes=EXCLUDED.scopes",
            {"c": cid, "n": name, "h": crypto.hash_password(secret), "g": grants, "s": scopes})
    redirects = [r.strip() for r in s.dashboard_redirect_uris.split(",") if r.strip()]
    await db.execute(
        "INSERT INTO clients(client_id, name, client_type, grant_types, scopes, redirect_uris, description) "
        "VALUES ('idp-dashboard', 'IDP Dashboard (SPA)', 'public', ARRAY['authorization_code','refresh_token'], ARRAY['openid'], :r, "
        "'Officer workbench and operations dashboard') ON CONFLICT (client_id) DO UPDATE SET redirect_uris=EXCLUDED.redirect_uris",
        {"r": redirects})
    await db.execute(
        "INSERT INTO clients(client_id, name, client_type, grant_types, scopes, description) "
        "VALUES ('idp-cli', 'IDP CLI / automated tests', 'public', ARRAY['password','refresh_token'], ARRAY['openid'], "
        "'Resource-owner password grant; only honoured when ALLOW_PASSWORD_GRANT=true') ON CONFLICT (client_id) DO NOTHING")
