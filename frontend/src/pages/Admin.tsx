import { useState } from "react";
import { Badge, ErrorBox, Hero, Json, Loading, ms, num, Tabs, when } from "../components/ui";
import { api, API, useApi } from "../lib/api";

const ROLES = ["admin", "approver", "reviewer", "sdf_author"];

export default function Admin() {
  const [tab, setTab] = useState("users");
  return (
    <>
      <Hero kicker="Identity (OAuth 2.0, local & enterprise LDAP), service clients and AI providers" title="Administration" />
      <div className="card">
        <Tabs value={tab} onChange={setTab} tabs={[{ id: "users", label: "Users & roles" }, { id: "clients", label: "OAuth clients" },
          { id: "ldap", label: "Enterprise sign-in (LDAP)" }, { id: "llm", label: "AI models" }, { id: "logins", label: "Sign-in log" }]} />
        {tab === "users" && <Users />}
        {tab === "clients" && <Clients />}
        {tab === "ldap" && <Ldap />}
        {tab === "llm" && <Llm />}
        {tab === "logins" && <Logins />}
      </div>
    </>
  );
}

function Users() {
  const list = useApi<any[]>(`${API.auth}/v1/users`);
  const [edit, setEdit] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const save = async () => {
    setErr(null);
    try {
      const body = { ...edit, services: String(edit.services ?? "").split(",").map((s: string) => s.trim()).filter(Boolean),
                     departments: String(edit.departments ?? "").split(",").map((s: string) => s.trim()).filter(Boolean) };
      if (edit.id) await api(`${API.auth}/v1/users/${edit.id}`, { method: "PUT", json: body });
      else await api(`${API.auth}/v1/users`, { method: "POST", json: body });
      setEdit(null);
      list.reload();
    } catch (e: any) {
      setErr(e.message);
    }
  };
  return (
    <div className="stack">
      <div><button className="btn small" onClick={() => setEdit({ username: "", roles: ["reviewer"], services: "*", departments: "", auth_source: "local", active: true })}>Add user</button></div>
      {edit ? (
        <div className="card" style={{ boxShadow: "none", border: "1px solid var(--line)" }}>
          <div className="grid g3">
            <label className="field">Username<input value={edit.username} disabled={!!edit.id} onChange={(e) => setEdit({ ...edit, username: e.target.value })} /></label>
            <label className="field">Display name<input value={edit.display_name ?? ""} onChange={(e) => setEdit({ ...edit, display_name: e.target.value })} /></label>
            <label className="field">Arabic name<input dir="rtl" value={edit.display_name_ar ?? ""} onChange={(e) => setEdit({ ...edit, display_name_ar: e.target.value })} /></label>
            <label className="field">Email<input value={edit.email ?? ""} onChange={(e) => setEdit({ ...edit, email: e.target.value })} /></label>
            <label className="field">Source<select value={edit.auth_source} disabled={!!edit.id} onChange={(e) => setEdit({ ...edit, auth_source: e.target.value })}><option>local</option><option>ldap</option></select></label>
            <label className="field">Password {edit.id ? "(leave empty to keep)" : ""}<input type="password" value={edit.password ?? ""} onChange={(e) => setEdit({ ...edit, password: e.target.value })} /></label>
            <label className="field">Approver services (comma, * or prefix*)<input value={Array.isArray(edit.services) ? edit.services.join(",") : edit.services} onChange={(e) => setEdit({ ...edit, services: e.target.value })} /></label>
            <label className="field">Departments<input value={Array.isArray(edit.departments) ? edit.departments.join(",") : edit.departments} onChange={(e) => setEdit({ ...edit, departments: e.target.value })} /></label>
            <div className="field">Roles<div className="row">{ROLES.map((r) => (
              <label key={r} className="row small"><input type="checkbox" checked={edit.roles.includes(r)}
                onChange={(e) => setEdit({ ...edit, roles: e.target.checked ? [...edit.roles, r] : edit.roles.filter((x: string) => x !== r) })} />{r}</label>))}</div></div>
            <label className="row small"><input type="checkbox" checked={edit.active} onChange={(e) => setEdit({ ...edit, active: e.target.checked })} /> active</label>
          </div>
          <ErrorBox error={err} />
          <div className="row" style={{ marginTop: 12 }}><button className="btn" onClick={save}>Save</button><button className="btn ghost" onClick={() => setEdit(null)}>Cancel</button></div>
        </div>
      ) : null}
      {!list.data ? <Loading /> : (
        <table><thead><tr><th>User</th><th>Source</th><th>Roles</th><th>Services</th><th>Status</th><th>Last sign-in</th><th /></tr></thead>
          <tbody>{list.data.map((u) => (
            <tr key={u.id}><td><b>{u.username}</b><div className="small muted">{u.display_name} {u.email ? `· ${u.email}` : ""}</div></td><td>{u.auth_source}</td>
              <td>{u.roles.map((r: string) => <span key={r} className="chip">{r}</span>)}</td><td className="small">{u.services.join(", ")}</td>
              <td><Badge value={u.active ? "ok" : "skipped"} label={u.active ? "active" : "disabled"} /></td><td className="small">{when(u.last_login_at)}</td>
              <td><button className="btn ghost small" onClick={() => setEdit({ ...u, password: "" })}>Edit</button></td></tr>))}</tbody></table>
      )}
    </div>
  );
}

function Clients() {
  const list = useApi<any[]>(`${API.auth}/v1/clients`);
  const [secret, setSecret] = useState<any>(null);
  const rotate = async (id: string) => setSecret(await api(`${API.auth}/v1/clients/${id}/rotate-secret`, { method: "POST" }));
  return (
    <div className="stack">
      {secret ? <div className="note">New secret for <b>{secret.client_id}</b>: <code>{secret.client_secret}</code> - store it now; it is not shown again.</div> : null}
      {!list.data ? <Loading /> : (
        <table><thead><tr><th>Client</th><th>Type</th><th>Grants</th><th>Scopes</th><th>Token TTL</th><th>Last used</th><th /></tr></thead>
          <tbody>{list.data.map((c) => (
            <tr key={c.client_id}><td><b className="mono">{c.client_id}</b><div className="small muted">{c.name}</div></td><td>{c.client_type}</td>
              <td className="small">{c.grant_types.join(", ")}</td><td>{c.scopes.map((s: string) => <span key={s} className="chip">{s}</span>)}</td>
              <td>{c.token_ttl_s}s</td><td className="small">{when(c.last_used_at)}</td>
              <td>{c.client_type === "confidential" ? <button className="btn ghost small" onClick={() => rotate(c.client_id)}>Rotate secret</button> : null}</td></tr>))}</tbody></table>
      )}
    </div>
  );
}

function Ldap() {
  const cfg = useApi<any>(`${API.auth}/v1/settings/ldap`);
  const [form, setForm] = useState<any>(null);
  const [test, setTest] = useState<any>(null);
  const [user, setUser] = useState({ username: "", password: "" });
  const [err, setErr] = useState<string | null>(null);
  const f = form ?? cfg.data;
  if (!f) return <Loading />;
  const set = (k: string, v: any) => setForm({ ...f, [k]: v });
  const save = async () => {
    setErr(null);
    try {
      await api(`${API.auth}/v1/settings/ldap`, { method: "PUT", json: f });
      cfg.reload();
      setForm(null);
    } catch (e: any) {
      setErr(e.message);
    }
  };
  return (
    <div className="stack">
      <div className="note">Enterprise sign-in is optional. When enabled, the sign-in page offers "Enterprise (LDAP / AD)"; users are authenticated with a
        directory bind, roles come from group membership (role map), and approver service assignments are managed here.</div>
      <div className="grid g3">
        <label className="row"><input type="checkbox" checked={!!f.enabled} onChange={(e) => set("enabled", e.target.checked)} /> Enabled</label>
        {["url", "bind_dn", "bind_password", "base_dn", "user_filter", "group_attr", "default_role"].map((k) => (
          <label key={k} className="field">{k}<input type={k === "bind_password" ? "password" : "text"} value={f[k] ?? ""} onChange={(e) => set(k, e.target.value)} /></label>
        ))}
        <label className="row"><input type="checkbox" checked={!!f.use_ssl} onChange={(e) => set("use_ssl", e.target.checked)} /> LDAPS</label>
      </div>
      <label className="field">Group → role map (JSON)<textarea className="mono" value={JSON.stringify(f.role_map ?? {}, null, 1)}
        onChange={(e) => { try { set("role_map", JSON.parse(e.target.value)); } catch { /* keep typing */ } }} /></label>
      <ErrorBox error={err} />
      <div className="row"><button className="btn" onClick={save}>Save</button>
        <input placeholder="test user" value={user.username} onChange={(e) => setUser({ ...user, username: e.target.value })} />
        <input placeholder="password" type="password" value={user.password} onChange={(e) => setUser({ ...user, password: e.target.value })} />
        <button className="btn ghost" onClick={async () => setTest(await api(`${API.auth}/v1/settings/ldap/test`, { method: "POST", json: { config: f, ...user } }))}>Test connection</button></div>
      {test ? <Json value={test} /> : null}
    </div>
  );
}

function Llm() {
  const prov = useApi<any>(`${API.llm}/v1/providers`, [], 20000);
  const usage = useApi<any>(`${API.llm}/v1/usage?hours=168`);
  const [err, setErr] = useState<string | null>(null);
  const activate = async (name: string) => {
    setErr(null);
    try {
      await api(`${API.llm}/v1/providers/active`, { method: "PUT", json: { provider: name } });
      prov.reload();
    } catch (e: any) {
      setErr(e.message);
    }
  };
  return (
    <div className="stack">
      <div className="note">Production runs Qwen2.5-VL on the two on-premise NVIDIA L40S GPUs (vLLM, tensor parallel). Cloud providers are for testing only and are
        blocked unless ALLOW_CLOUD=true (data residency, BRD 14.2). The mock provider runs fully offline - agents then use their deterministic engines.</div>
      <ErrorBox error={err} />
      {!prov.data ? <Loading /> : (
        <>
          <div className="row"><span>Active: <b>{prov.data.active}</b></span><span className="muted">· embeddings: {prov.data.embed}</span>
            <span className="muted">· fallback: {prov.data.fallback || "none"}</span><span className="muted">· cloud allowed: {String(prov.data.allow_cloud)}</span></div>
          <table><thead><tr><th>Provider</th><th>Kind</th><th>Model</th><th>Location</th><th>Health</th><th /></tr></thead>
            <tbody>{prov.data.providers.map((p: any) => (
              <tr key={p.name}><td><b>{p.name}</b> {p.active ? <Badge value="ok" label="active" /> : null}</td><td>{p.kind}</td><td className="mono small">{p.model}</td>
                <td>{p.on_prem ? "on-premise" : "cloud"}</td><td><Badge value={p.health?.ok ? "PASS" : "FAIL"} label={p.health?.ok ? "healthy" : (p.health?.error ?? p.health?.note ?? "down").slice(0, 60)} /></td>
                <td>{!p.active && p.allowed && !p.name.includes("embed") ? <button className="btn ghost small" onClick={() => activate(p.name)}>Activate</button> : null}</td></tr>))}</tbody></table>
        </>
      )}
      <h3>Usage (7 days)</h3>
      {!usage.data ? <Loading /> : (
        <table><thead><tr><th>Provider</th><th>Model</th><th>Purpose</th><th>Calls</th><th>OK</th><th>Avg</th><th>p95</th><th>Tokens in / out</th></tr></thead>
          <tbody>{usage.data.rows.map((r: any, i: number) => (
            <tr key={i}><td>{r.provider}</td><td className="small mono">{r.model}</td><td className="small">{r.purpose}</td><td className="tnum">{r.calls}</td><td className="tnum">{r.ok}</td>
              <td className="tnum">{ms(r.avg_latency_ms)}</td><td className="tnum">{ms(r.p95_latency_ms)}</td><td className="tnum">{num(r.prompt_tokens)} / {num(r.completion_tokens)}</td></tr>))}</tbody></table>
      )}
    </div>
  );
}

function Logins() {
  const ev = useApi<any[]>(`${API.auth}/v1/login-events?limit=300`);
  return !ev.data ? <Loading /> : (
    <table><thead><tr><th>Time</th><th>User</th><th>Method</th><th>Result</th><th>Reason</th><th>IP</th><th>Client</th></tr></thead>
      <tbody>{ev.data.map((e) => (
        <tr key={e.id}><td className="small">{when(e.ts)}</td><td>{e.username}</td><td>{e.auth_source}</td><td><Badge value={e.success ? "PASS" : "FAIL"} label={e.success ? "success" : "failed"} /></td>
          <td className="small">{e.reason}</td><td className="small">{e.ip}</td><td className="small">{e.client_id}</td></tr>))}</tbody></table>
  );
}
