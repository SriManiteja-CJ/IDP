-- auth-service schema: users, OAuth2 clients, codes, refresh tokens, signing keys, settings
CREATE TABLE IF NOT EXISTS users (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  username         text NOT NULL UNIQUE,
  email            text,
  display_name     text,
  display_name_ar  text,
  password_hash    text,
  auth_source      text NOT NULL DEFAULT 'local',      -- local | ldap
  roles            text[] NOT NULL DEFAULT '{}',
  services         text[] NOT NULL DEFAULT '{}',       -- approver service assignments ('*' = all)
  departments      text[] NOT NULL DEFAULT '{}',
  active           boolean NOT NULL DEFAULT true,
  failed_attempts  int NOT NULL DEFAULT 0,
  locked_until     timestamptz,
  last_login_at    timestamptz,
  ldap_dn          text,
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS clients (
  client_id      text PRIMARY KEY,
  name           text NOT NULL,
  secret_hash    text,                                  -- null for public (PKCE) clients
  client_type    text NOT NULL DEFAULT 'confidential',  -- confidential | public
  grant_types    text[] NOT NULL,
  scopes         text[] NOT NULL DEFAULT '{}',
  redirect_uris  text[] NOT NULL DEFAULT '{}',
  roles          text[] NOT NULL DEFAULT '{}',
  token_ttl_s    int NOT NULL DEFAULT 900,
  active         boolean NOT NULL DEFAULT true,
  description    text,
  created_at     timestamptz NOT NULL DEFAULT now(),
  last_used_at   timestamptz
);

CREATE TABLE IF NOT EXISTS auth_codes (
  code            text PRIMARY KEY,
  client_id       text NOT NULL REFERENCES clients(client_id),
  user_id         uuid NOT NULL REFERENCES users(id),
  redirect_uri    text NOT NULL,
  scope           text NOT NULL DEFAULT '',
  code_challenge  text,
  challenge_method text,
  nonce           text,
  expires_at      timestamptz NOT NULL,
  used            boolean NOT NULL DEFAULT false
);

CREATE TABLE IF NOT EXISTS refresh_tokens (
  token_hash   text PRIMARY KEY,
  user_id      uuid NOT NULL REFERENCES users(id),
  client_id    text NOT NULL,
  scope        text NOT NULL DEFAULT '',
  expires_at   timestamptz NOT NULL,
  revoked      boolean NOT NULL DEFAULT false,
  created_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS revoked_jti (
  jti        text PRIMARY KEY,
  expires_at timestamptz NOT NULL
);

CREATE TABLE IF NOT EXISTS signing_keys (
  kid          text PRIMARY KEY,
  private_enc  text NOT NULL,
  public_jwk   jsonb NOT NULL,
  active       boolean NOT NULL DEFAULT true,
  created_at   timestamptz NOT NULL DEFAULT now(),
  retired_at   timestamptz
);

CREATE TABLE IF NOT EXISTS settings (
  key         text PRIMARY KEY,
  value       jsonb NOT NULL,
  updated_by  text,
  updated_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS login_events (
  id          bigserial PRIMARY KEY,
  ts          timestamptz NOT NULL DEFAULT now(),
  username    text,
  auth_source text,
  success     boolean NOT NULL,
  reason      text,
  ip          text,
  client_id   text
);
CREATE INDEX IF NOT EXISTS login_events_ts ON login_events(ts DESC);
