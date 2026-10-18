from __future__ import annotations

from functools import lru_cache

from idp_common.config import BaseServiceSettings


class Settings(BaseServiceSettings):
    service_name: str = "auth-service"
    db_schema: str = "auth"

    public_issuer: str = "http://auth-service:8000"   # iss claim; must equal AUTH_ISSUER in other services
    public_base_url: str = "http://localhost:8080/auth"  # browser-facing URL (through the gateway)
    key_encryption_secret: str = "change-me-key-encryption-secret"
    access_token_ttl_s: int = 900
    refresh_token_ttl_s: int = 8 * 3600
    code_ttl_s: int = 120
    allow_password_grant: bool = False   # ROPC for CLI / automated tests only
    max_failed_logins: int = 5
    lockout_minutes: int = 15

    # bootstrap
    admin_username: str = "admin"
    admin_password: str = "Admin@12345"
    seed_demo_users: bool = True
    demo_password: str = "Passw0rd!"
    dashboard_redirect_uris: str = "http://localhost:8080/callback,http://localhost:5173/callback"
    portal_client_secret: str = "portal-secret-change-me"
    internal_client_secret: str = "internal-secret-change-me"

    # LDAP defaults (editable at runtime from the admin console)
    ldap_enabled: bool = False
    ldap_url: str = "ldap://openldap:389"
    ldap_bind_dn: str = "cn=admin,dc=uaq,dc=gov,dc=ae"
    ldap_bind_password: str = "admin"
    ldap_base_dn: str = "dc=uaq,dc=gov,dc=ae"
    ldap_user_filter: str = "(|(uid={username})(sAMAccountName={username})(mail={username}))"
    ldap_group_attr: str = "memberOf"
    ldap_role_map: str = "cn=idp-admins:admin,cn=idp-approvers:approver,cn=idp-reviewers:reviewer,cn=idp-sdf-authors:sdf_author"
    ldap_use_ssl: bool = False
    ldap_default_role: str = "reviewer"


@lru_cache
def settings() -> Settings:
    return Settings()
