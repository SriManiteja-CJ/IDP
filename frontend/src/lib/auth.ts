// OAuth 2.0 authorization-code + PKCE for the dashboard SPA (public client "idp-dashboard").
// Tokens live in sessionStorage (cleared with the tab); refresh tokens rotate on every use.

const AUTH = "/api/auth";
const CLIENT_ID = "idp-dashboard";
const KEY = "uaq-idp-session";

export interface Session {
  access_token: string;
  refresh_token?: string;
  expires_at: number;
  user: User;
}

export interface User {
  sub: string;
  name: string;
  name_ar?: string;
  email?: string;
  roles: string[];
  services: string[];
  departments: string[];
  auth_source?: string;
}

function b64url(bytes: ArrayBuffer | Uint8Array): string {
  const arr = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
  let s = "";
  arr.forEach((b) => (s += String.fromCharCode(b)));
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function decodeJwt(token: string): Record<string, any> {
  const p = token.split(".")[1].replace(/-/g, "+").replace(/_/g, "/");
  const json = decodeURIComponent(
    atob(p).split("").map((c) => "%" + ("00" + c.charCodeAt(0).toString(16)).slice(-2)).join(""),
  );
  return JSON.parse(json);
}

function redirectUri(): string {
  return `${window.location.origin}/callback`;
}

export async function login(returnTo = "/"): Promise<void> {
  const verifier = b64url(crypto.getRandomValues(new Uint8Array(32)));
  const challenge = b64url(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier)));
  const state = b64url(crypto.getRandomValues(new Uint8Array(16)));
  sessionStorage.setItem("pkce", JSON.stringify({ verifier, state, returnTo }));
  const q = new URLSearchParams({
    response_type: "code", client_id: CLIENT_ID, redirect_uri: redirectUri(), scope: "openid",
    state, code_challenge: challenge, code_challenge_method: "S256",
  });
  window.location.assign(`${AUTH}/oauth2/authorize?${q}`);
}

function store(tok: any): Session {
  const c = decodeJwt(tok.access_token);
  const s: Session = {
    access_token: tok.access_token,
    refresh_token: tok.refresh_token,
    expires_at: Date.now() + (tok.expires_in ?? 900) * 1000,
    user: {
      sub: c.sub, name: c.name ?? c.preferred_username, name_ar: c.name_ar, email: c.email, roles: c.roles ?? [],
      services: c.services ?? [], departments: c.departments ?? [], auth_source: c.auth_source,
    },
  };
  sessionStorage.setItem(KEY, JSON.stringify(s));
  return s;
}

export async function handleCallback(): Promise<string> {
  const params = new URLSearchParams(window.location.search);
  const saved = JSON.parse(sessionStorage.getItem("pkce") ?? "{}");
  if (!params.get("code")) throw new Error(params.get("error_description") ?? "missing authorization code");
  if (params.get("state") !== saved.state) throw new Error("state mismatch - please sign in again");
  const body = new URLSearchParams({
    grant_type: "authorization_code", code: params.get("code")!, redirect_uri: redirectUri(),
    client_id: CLIENT_ID, code_verifier: saved.verifier,
  });
  const r = await fetch(`${AUTH}/oauth2/token`, { method: "POST", body });
  const tok = await r.json();
  if (!r.ok) throw new Error(tok.error_description ?? "token exchange failed");
  sessionStorage.removeItem("pkce");
  store(tok);
  return saved.returnTo ?? "/";
}

export function session(): Session | null {
  try {
    const raw = sessionStorage.getItem(KEY);
    return raw ? (JSON.parse(raw) as Session) : null;
  } catch {
    return null;
  }
}

let refreshing: Promise<Session | null> | null = null;

export async function accessToken(): Promise<string | null> {
  const s = session();
  if (!s) return null;
  if (Date.now() < s.expires_at - 60_000) return s.access_token;
  if (!s.refresh_token) return null;
  refreshing ??= (async () => {
    const r = await fetch(`${AUTH}/oauth2/token`, {
      method: "POST",
      body: new URLSearchParams({ grant_type: "refresh_token", refresh_token: s.refresh_token!, client_id: CLIENT_ID }),
    });
    refreshing = null;
    if (!r.ok) {
      sessionStorage.removeItem(KEY);
      return null;
    }
    return store(await r.json());
  })();
  const ns = await refreshing;
  return ns?.access_token ?? null;
}

export async function logout(): Promise<void> {
  const s = session();
  sessionStorage.removeItem(KEY);
  if (s?.refresh_token) {
    await fetch(`${AUTH}/oauth2/revoke`, { method: "POST", body: new URLSearchParams({ token: s.refresh_token }) }).catch(() => {});
  }
  window.location.assign("/");
}

export function hasRole(...roles: string[]): boolean {
  const u = session()?.user;
  if (!u) return false;
  return u.roles.includes("admin") || roles.some((r) => u.roles.includes(r));
}
