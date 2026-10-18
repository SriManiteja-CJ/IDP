import { useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { Badge, ErrorBox, Hero, Json, Loading, Tabs } from "../components/ui";
import { api, API, qs, useApi } from "../lib/api";
import { hasRole } from "../lib/auth";
import { useI18n } from "../lib/i18n";

export function ServiceCatalogue() {
  const { t, lang } = useI18n();
  const nav = useNavigate();
  const [dept, setDept] = useState("");
  const [q, setQ] = useState("");
  const list = useApi<any[]>(`${API.sdf}/v1/releases/current/service${qs({ department: dept })}`);
  const rows = useMemo(() => (list.data ?? []).filter((s) => !q || `${s.service_id} ${s.name_en} ${s.name_ar} ${s.group}`.toLowerCase().includes(q.toLowerCase())), [list.data, q]);
  return (
    <>
      <Hero kicker="Service Definition File (SDF) · services are data, not code (FR-014)" title={t("Service catalogue")} />
      <div className="card">
        <div className="row" style={{ marginBottom: 12 }}>
          <input placeholder={t("Search")} value={q} onChange={(e) => setQ(e.target.value)} style={{ minWidth: 280 }} />
          <select value={dept} onChange={(e) => setDept(e.target.value)} aria-label="Department">
            <option value="">All departments</option><option>Municipality</option><option value="DED">Economy (DED)</option><option value="TAD">Tourism (TAD)</option>
          </select>
          <span className="muted small" style={{ marginInlineStart: "auto" }}>{rows.length} service(s)</span>
        </div>
        <ErrorBox error={list.error} />
        {!list.data ? <Loading /> : (
          <div className="table-wrap">
            <table>
              <thead><tr><th>Service</th><th>Department / group</th><th>Applicant</th><th>AI level</th><th>STP</th><th>Documents</th><th>Rules (DSL)</th><th>Fines</th></tr></thead>
              <tbody>
                {rows.map((s) => (
                  <tr key={s.service_id} className="click" onClick={() => nav(`/services/${encodeURIComponent(s.service_id)}`)}>
                    <td><b>{s.service_id}</b><div className="small">{lang === "ar" && s.name_ar ? s.name_ar : s.name_en}</div></td>
                    <td>{s.department}<div className="small muted">{s.group}</div></td><td className="small">{s.applicant_types}</td>
                    <td><span className="chip">{s.ai_level}</span></td><td>{s.stp_eligible}</td><td className="tnum">{s.documents}</td>
                    <td className="tnum">{s.rules} <span className="muted">({s.rules_dsl})</span></td><td>{s.requires_fines_clearance ? "required" : "-"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </>
  );
}

export function ServiceDetail() {
  const { id } = useParams();
  const { lang } = useI18n();
  const [tab, setTab] = useState("documents");
  const [version, setVersion] = useState("current");
  const releases = useApi<any[]>(`${API.sdf}/v1/releases`);
  const svc = useApi<any>(`${API.sdf}/v1/releases/${version}/service/${encodeURIComponent(id!)}`, [version]);
  const rel = releases.data?.find((r) => (version === "current" ? r.status === "approved" : r.version === version));
  const editable = rel?.status === "draft" && hasRole("sdf_author");
  if (svc.error) return <ErrorBox error={svc.error} />;
  if (!svc.data) return <Loading />;
  const s = svc.data;
  return (
    <>
      <Hero kicker={`${s.department} · ${s.group} · release ${s._release} v${s._version}`} title={`${s.service_id} - ${lang === "ar" && s.name_ar ? s.name_ar : s.name_en}`}
            actions={
              <select value={version} onChange={(e) => setVersion(e.target.value)} aria-label="Release" style={{ background: "rgba(255,255,255,.15)", color: "#fff" }}>
                <option value="current">effective release</option>
                {(releases.data ?? []).map((r) => <option key={r.version} value={r.version}>{r.version} ({r.status})</option>)}
              </select>
            }>
        {s.purpose}
      </Hero>
      <div className="card">
        <div className="kv" style={{ marginBottom: 16 }}>
          <div>Applicant types</div><div>{s.applicant_types}</div>
          <div>AI level / STP</div><div>{s.ai_level} / {s.stp_eligible} {s.auto_reject_enabled ? "· auto-reject ON" : "· rejections need an officer"}</div>
          <div>Allowed formats</div><div>{(s.allowed_formats ?? []).join(", ")}</div>
          <div>Review route</div><div>{(s.review_route ?? []).join(" → ")}</div>
          <div>After approve</div><div>{s.post_verification_step}</div>
          <div>Fines clearance (G31)</div><div>{s.requires_fines_clearance ? "required" : "not required"}</div>
        </div>
        {!editable ? <div className="note">Read-only view. To change this service, create a draft release (SDF releases) and edit it there; it takes effect
          when an administrator approves the release with an effective date - no code change or redeployment.</div> : null}
        <Tabs value={tab} onChange={setTab} tabs={[
          { id: "documents", label: `Documents (${s.documents.length})` }, { id: "rules", label: `Rules (${s.rules.length})` },
          { id: "data", label: `Application data (${s.application_data.length})` }, { id: "json", label: "JSON" },
        ]} />
        {tab === "documents" && (
          <table>
            <thead><tr><th>#</th><th>Attachment</th><th>Role / type</th><th>Req</th><th>Condition</th><th>Fields used by rules</th></tr></thead>
            <tbody>{s.documents.map((d: any) => (
              <tr key={d.role}><td>{d.seq}</td><td>{d.label_en}<div className="rtl small muted">{d.label_ar}</div></td>
                <td className="mono small">{d.role}<div><Link to={`/doc-types?id=${d.doc_type_id}`}>{(d.accepted_doc_types?.length ? d.accepted_doc_types : [d.doc_type_id]).join(" | ")}</Link></div></td>
                <td><span className="chip">{d.requirement}</span></td>
                <td className="small" style={{ maxWidth: 280 }}>{d.condition ? <code>{d.condition}</code> : d.condition_text || "-"}</td>
                <td className="small">{(d.fields_used ?? []).join(", ") || "-"}</td></tr>))}</tbody>
          </table>
        )}
        {tab === "rules" && <RuleEditor service={s} version={rel?.version ?? version} editable={editable} onSaved={svc.reload} />}
        {tab === "data" && (
          <table><thead><tr><th>Key</th><th>Label</th><th>Type</th><th>Mandatory</th><th>Basis / note</th></tr></thead>
            <tbody>{s.application_data.map((f: any) => (
              <tr key={f.key}><td className="mono">{f.key}</td><td>{f.label_en}</td><td>{f.type}</td><td>{f.mandatory ? "M" : "O"}</td><td className="small">{f.basis} {f.note}</td></tr>))}</tbody></table>
        )}
        {tab === "json" && <Json value={s} />}
      </div>
    </>
  );
}

function RuleEditor({ service, version, editable, onSaved }: any) {
  const [edit, setEdit] = useState<Record<string, string>>({});
  const [proposal, setProposal] = useState<Record<string, any>>({});
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const compile = async (rule: any) => {
    setErr(null);
    try {
      const r = await api(`${API.sdf}/v1/rule-compiler`, { method: "POST", json: { service_id: service.service_id, rule_id: rule.rule_id, version } });
      setProposal({ ...proposal, [rule.rule_id]: r });
      if (r.candidate) setEdit({ ...edit, [rule.rule_id]: r.candidate });
    } catch (e: any) {
      setErr(e.message);
    }
  };
  const validate = async (rid: string) => {
    const r = await api(`${API.sdf}/v1/dsl/validate`, { method: "POST", json: { expression: edit[rid], service_id: service.service_id, version } });
    setProposal({ ...proposal, [rid]: { ...(proposal[rid] ?? {}), validation: r } });
  };
  const save = async () => {
    setErr(null);
    const body = { ...service, rules: service.rules.map((r: any) => (edit[r.rule_id] !== undefined ? { ...r, expression: edit[r.rule_id] || null } : r)) };
    try {
      const r = await api(`${API.sdf}/v1/releases/${version}/service/${encodeURIComponent(service.service_id)}`, { method: "PUT", json: body });
      setMsg(`Saved as version ${r.version}${r.unchanged ? " (unchanged)" : ""}`);
      setEdit({});
      onSaved();
    } catch (e: any) {
      setErr(e.message);
    }
  };
  return (
    <div className="stack">
      <div className="note">Rules with an expression are deterministic (<code>dsl</code>). Rules without one are evaluated by the LLM rule-judge agent and
        go to an officer (REFER) whenever it is not confident. The rule-compiler agent proposes an expression; an SDF author reviews and saves it.</div>
      <ErrorBox error={err} />
      {msg ? <div className="note">{msg}</div> : null}
      {service.rules.map((r: any) => (
        <div key={r.rule_id} className="card" style={{ boxShadow: "none", border: "1px solid var(--line)", padding: 14 }}>
          <div className="row between">
            <span><b className="mono">{r.rule_id}</b> <span className="chip">{r.class}</span> <span className="chip">{r.expression ? "dsl" : "llm"}</span>
              <span className="muted small"> v{r.version} · on fail {r.on_fail} · {r.error_code} · {r.basis}</span></span>
            {editable ? <button className="btn ghost small" onClick={() => compile(r)}>Propose expression (agent)</button> : null}
          </div>
          <div style={{ margin: "8px 0" }}>{r.condition}</div>
          {editable ? (
            <div className="stack">
              <textarea className="mono" value={edit[r.rule_id] ?? r.expression ?? ""} onChange={(e) => setEdit({ ...edit, [r.rule_id]: e.target.value })}
                        placeholder="e.g. doc('VEHICLE_OWNERSHIP').vehicle_type IN L14" style={{ minHeight: 54 }} />
              <div className="row">
                <button className="btn ghost small" onClick={() => validate(r.rule_id)} disabled={!edit[r.rule_id]}>Validate</button>
                {proposal[r.rule_id]?.validation ? (
                  <span className="small">{proposal[r.rule_id].validation.valid ? <Badge value="PASS" label="valid" /> : <Badge value="FAIL" label="invalid" />}
                    {" "}{[...(proposal[r.rule_id].validation.errors ?? []), ...(proposal[r.rule_id].validation.warnings ?? [])].join("; ")}</span>
                ) : null}
                {proposal[r.rule_id]?.method ? <span className="small muted">proposed by {proposal[r.rule_id].method} {proposal[r.rule_id].rationale}</span> : null}
              </div>
            </div>
          ) : r.expression ? <code>{r.expression}</code> : <span className="muted small">plain-language rule (LLM-judged)</span>}
        </div>
      ))}
      {editable ? <div><button className="btn" onClick={save} disabled={!Object.keys(edit).length}>Save service to draft {version}</button></div> : null}
    </div>
  );
}

export function DocTypes() {
  const list = useApi<any[]>(`${API.sdf}/v1/releases/current/doc_type${qs({ full: true })}`);
  const [sel, setSel] = useState<string | null>(new URLSearchParams(window.location.search).get("id"));
  const [q, setQ] = useState("");
  const d = list.data?.find((x) => x.doc_type_id === sel);
  return (
    <>
      <Hero kicker="Canonical document types (BRD 11.2-11.4) · classification labels and extraction schemas" title="Document library" />
      <div className="split">
        <div className="card">
          <input placeholder="Search" value={q} onChange={(e) => setQ(e.target.value)} style={{ width: "100%", marginBottom: 10 }} />
          {!list.data ? <Loading /> : (
            <div className="table-wrap" style={{ maxHeight: 700, overflowY: "auto" }}>
              <table><thead><tr><th>Type</th><th>Verify</th><th>Exp</th><th>QR</th><th>Stamp</th><th>Sign</th><th>Fields</th></tr></thead>
                <tbody>{list.data.filter((x) => !q || `${x.doc_type_id} ${x.name_en} ${x.name_ar}`.toLowerCase().includes(q.toLowerCase())).map((x) => (
                  <tr key={x.doc_type_id} className="click" onClick={() => setSel(x.doc_type_id)} style={sel === x.doc_type_id ? { background: "var(--brand-tint)" } : undefined}>
                    <td><b className="mono small">{x.doc_type_id}</b><div className="small">{x.name_en}</div></td><td className="small">{x.verify}</td>
                    <td>{x.exp ? "Y" : x.max_age_param ?? "-"}</td><td>{x.qr}</td><td>{x.stamp}</td><td>{x.sign}</td><td className="tnum">{x.fields.length}</td></tr>))}</tbody></table>
            </div>
          )}
        </div>
        <div className="card">
          {!d ? <div className="muted">Select a document type.</div> : (
            <div className="stack">
              <h3>{d.doc_type_id} · {d.name_en}</h3><div className="rtl">{d.name_ar}</div>
              <div className="kv">
                <div>Accepted issuers</div><div>{d.accepted_issuers}</div><div>Category</div><div>{d.category}</div>
                <div>Verification</div><div>{d.verify}{d.e_document ? " · e-document (no signature expected)" : ""}</div>
                <div>Validity</div><div>{d.validity_rule}</div><div>Parts</div><div>{d.parts === 0 ? "all pages" : d.parts}</div>
                <div>Title aliases</div><div>{(d.aliases ?? []).map((a: string) => <span key={a} className="chip">{a}</span>)}</div>
              </div>
              <table><thead><tr><th>Field</th><th>Mandatory</th></tr></thead>
                <tbody>{d.fields.map((f: any) => <tr key={f.name}><td className="mono">{f.name}</td><td>{f.mandatory ? "M" : "O"}</td></tr>)}</tbody></table>
              {d.extraction_notes ? <div className="note">{d.extraction_notes}</div> : null}
            </div>
          )}
        </div>
      </div>
    </>
  );
}

export function Releases() {
  const list = useApi<any[]>(`${API.sdf}/v1/releases`);
  const [from, setFrom] = useState("");
  const [ver, setVer] = useState("");
  const [eff, setEff] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [diff, setDiff] = useState<any>(null);
  const run = async (fn: () => Promise<any>) => {
    setErr(null);
    try {
      await fn();
      list.reload();
    } catch (e: any) {
      setErr(e.message);
    }
  };
  return (
    <>
      <Hero kicker="Versioned SDF - draft → submitted → approved (effective date) → retired" title="SDF releases" />
      <ErrorBox error={err} />
      {hasRole("sdf_author") ? (
        <div className="card row">
          <select value={from} onChange={(e) => setFrom(e.target.value)} aria-label="Clone from"><option value="">clone from…</option>
            {(list.data ?? []).map((r) => <option key={r.version}>{r.version}</option>)}</select>
          <input placeholder="new version e.g. 0.4.1" value={ver} onChange={(e) => setVer(e.target.value)} />
          <button className="btn" disabled={!from || !ver} onClick={() => run(() => api(`${API.sdf}/v1/releases`, { method: "POST", json: { from_version: from, version: ver } }))}>Create draft</button>
        </div>
      ) : null}
      <div className="card">
        {!list.data ? <Loading /> : (
          <table>
            <thead><tr><th>Version</th><th>Status</th><th>Effective from</th><th>Services</th><th>Created</th><th>Approved</th><th>Actions</th></tr></thead>
            <tbody>{list.data.map((r) => (
              <tr key={r.version}>
                <td className="mono"><b>{r.version}</b><div className="small muted">{r.notes}</div></td><td><Badge value={r.status} /></td>
                <td className="small">{r.effective_from ? new Date(r.effective_from).toLocaleString() : "-"}</td><td>{r.services}</td>
                <td className="small">{r.created_by}</td><td className="small">{r.approved_by ?? "-"}</td>
                <td className="row">
                  <button className="btn ghost small" onClick={async () => setDiff(await api(`${API.sdf}/v1/releases/${r.version}/diff`))}>Diff</button>
                  {r.status === "draft" ? <button className="btn ghost small" onClick={() => run(() => api(`${API.sdf}/v1/releases/${r.version}/status`, { method: "POST", json: { status: "submitted" } }))}>Submit</button> : null}
                  {["draft", "submitted"].includes(r.status) && hasRole("admin") ? (
                    <>
                      <input type="datetime-local" value={eff} onChange={(e) => setEff(e.target.value)} aria-label="Effective from" />
                      <button className="btn small" onClick={() => run(() => api(`${API.sdf}/v1/releases/${r.version}/status`, {
                        method: "POST", json: { status: "approved", effective_from: eff ? new Date(eff).toISOString() : undefined } }))}>Approve & publish</button>
                    </>
                  ) : null}
                  {r.status === "approved" && hasRole("admin") ? <button className="btn ghost small" onClick={() => run(() => api(`${API.sdf}/v1/releases/${r.version}/status`, { method: "POST", json: { status: "retired" } }))}>Retire</button> : null}
                </td>
              </tr>))}</tbody>
          </table>
        )}
      </div>
      {diff ? (
        <div className="card"><h3>Changes vs {diff.base ?? "-"}</h3>
          {diff.changes.length ? <table><thead><tr><th>Kind</th><th>Key</th><th>Change</th><th>Version</th></tr></thead>
            <tbody>{diff.changes.map((c: any) => <tr key={c.kind + c.key}><td>{c.kind}</td><td className="mono">{c.key}</td><td><span className="chip">{c.change}</span></td>
              <td>{c.old_version ?? "-"} → {c.new_version ?? "-"}</td></tr>)}</tbody></table> : <div className="muted">No differences.</div>}
        </div>
      ) : null}
    </>
  );
}
