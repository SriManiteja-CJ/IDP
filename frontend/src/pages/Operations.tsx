import { useState } from "react";
import { Link } from "react-router-dom";
import AgentFlow, { TraceTimeline } from "../components/AgentFlow";
import { SimpleBars } from "../components/charts";
import { Badge, ErrorBox, Hero, Json, Loading, ms, num, pct, Tabs, when } from "../components/ui";
import { api, API, qs, useApi } from "../lib/api";

export function Traces() {
  const [tab, setTab] = useState("agents");
  const [days, setDays] = useState(7);
  const agents = useApi<any[]>(`${API.adj}/v1/analytics/agents${qs({ days })}`, [], 30000);
  const llm = useApi<any[]>(`${API.adj}/v1/analytics/llm${qs({ days })}`, [], 30000);
  const adjG = useApi<any>(`${API.adj}/v1/pipeline`);
  const diG = useApi<any>(`${API.di}/v1/pipeline`);
  const recent = useApi<any[]>(`${API.adj}/v1/traces${qs({ kind: "graph", limit: 60 })}`, [], 15000);
  const [traceId, setTraceId] = useState<string | null>(null);
  const tr = useApi<any[]>(traceId ? `${API.adj}/v1/traces/${traceId}` : null, [traceId]);
  const agentRows = (agents.data ?? []).filter((r) => r.kind === "agent");
  return (
    <>
      <Hero kicker="Agentic AI observability · every agent, tool, rule and model call is a span" title="Agent traces"
            actions={<div className="pill-tabs">{[1, 7, 30].map((d) => <button key={d} className={days === d ? "on" : ""} onClick={() => setDays(d)}>{d}d</button>)}</div>} />
      <div className="card">
        <Tabs value={tab} onChange={setTab} tabs={[{ id: "agents", label: "Agent performance" }, { id: "pipelines", label: "Pipelines" },
          { id: "runs", label: "Recent runs" }, { id: "llm", label: "LLM usage" }]} />
        {tab === "agents" && (
          !agents.data ? <Loading /> : (
            <div className="stack" style={{ gap: 20 }}>
              <div>
                <h3>Average agent latency</h3>
                <SimpleBars data={agentRows.slice(0, 16).map((r) => ({ name: `${r.name.replace("agent.", "")}`, avg: Math.round(r.avg_ms) }))}
                            x="name" y="avg" vertical height={Math.max(220, agentRows.slice(0, 16).length * 28)} format={(v) => `${v} ms`} />
              </div>
              <table><thead><tr><th>Span</th><th>Service</th><th>Kind</th><th>Runs</th><th>Avg</th><th>p95</th><th>Errors</th><th>Warnings</th><th>Skipped</th><th>Error rate</th></tr></thead>
                <tbody>{agents.data.map((r) => (
                  <tr key={r.service + r.name}><td className="mono small">{r.name}</td><td className="small">{r.service}</td><td><span className="chip">{r.kind}</span></td>
                    <td className="tnum">{r.runs}</td><td className="tnum">{ms(r.avg_ms)}</td><td className="tnum">{ms(r.p95_ms)}</td><td className="tnum">{r.errors}</td>
                    <td className="tnum">{r.warnings}</td><td className="tnum">{r.skipped}</td>
                    <td><Badge value={(r.error_rate ?? 0) > 0.05 ? "FAIL" : (r.error_rate ?? 0) > 0 ? "UNCERTAIN" : "PASS"} label={pct(r.error_rate)} /></td></tr>))}</tbody></table>
            </div>
          )
        )}
        {tab === "pipelines" && (
          <div className="stack" style={{ gap: 24 }}>
            <div><h3>Adjudication pipeline (per application)</h3>{adjG.data ? <AgentFlow graph={adjG.data} spans={[]} /> : <Loading />}</div>
            <div><h3>Document intelligence pipeline (per attachment)</h3>{diG.data ? <AgentFlow graph={diG.data} spans={[]} /> : <Loading />}</div>
          </div>
        )}
        {tab === "runs" && (
          <div className="stack">
            <table><thead><tr><th>Pipeline</th><th>Service</th><th>Status</th><th>Started</th><th>Duration</th><th>Application</th></tr></thead>
              <tbody>{(recent.data ?? []).map((s) => (
                <tr key={s.span_id} className="click" onClick={() => setTraceId(s.trace_id)}>
                  <td className="mono small">{s.name}</td><td className="small">{s.service}</td><td><Badge value={s.status} /></td><td className="small">{when(s.started_at)}</td>
                  <td className="tnum">{ms(s.duration_ms)}</td>
                  <td onClick={(e) => e.stopPropagation()}>{s.application_id ? <Link to={`/applications/${s.application_id}`}>open</Link> : "-"}</td></tr>))}</tbody></table>
            {traceId ? (tr.data ? <TraceTimeline spans={tr.data} /> : <Loading />) : null}
          </div>
        )}
        {tab === "llm" && (
          !llm.data ? <Loading /> : (
            <table><thead><tr><th>Purpose</th><th>Provider</th><th>Model</th><th>Calls</th><th>Avg latency</th><th>Prompt tokens</th><th>Completion tokens</th><th>Errors</th></tr></thead>
              <tbody>{llm.data.map((r, i) => (
                <tr key={i}><td className="mono small">{r.name}</td><td>{r.provider}</td><td className="small">{r.model}</td><td className="tnum">{r.calls}</td>
                  <td className="tnum">{ms(r.avg_ms)}</td><td className="tnum">{num(r.prompt_tokens)}</td><td className="tnum">{num(r.completion_tokens)}</td><td className="tnum">{r.errors}</td></tr>))}
              </tbody></table>
          )
        )}
      </div>
    </>
  );
}

export function Compliance() {
  const [svc, setSvc] = useState("");
  const [days, setDays] = useState(30);
  const comp = useApi<any>(`${API.adj}/v1/analytics/compliance${qs({ days, service_id: svc })}`, [], 30000);
  const docs = useApi<any[]>(`${API.adj}/v1/analytics/documents${qs({ days })}`, [], 30000);
  const services = useApi<any[]>(`${API.adj}/v1/analytics/services${qs({ days })}`);
  return (
    <>
      <Hero kicker="Global rules G01-G33 and service rules · document authenticity & validity" title="Compliance"
            actions={
              <div className="row">
                <select value={svc} onChange={(e) => setSvc(e.target.value)} aria-label="Service" style={{ background: "rgba(255,255,255,.15)", color: "#fff" }}>
                  <option value="">All services</option>{(services.data ?? []).map((s) => <option key={s.service_id} value={s.service_id}>{s.service_id}</option>)}
                </select>
                <div className="pill-tabs">{[7, 30, 90].map((d) => <button key={d} className={days === d ? "on" : ""} onClick={() => setDays(d)}>{d}d</button>)}</div>
              </div>} />
      <ErrorBox error={comp.error} />
      <div className="grid g4">
        {(comp.data?.by_class ?? []).map((c: any) => (
          <div key={c.class} className="card stat">
            <div className="label">{c.class} pass rate</div><div className="value">{pct(c.pass_rate, 0)}</div>
            <div className="hint">{c.evaluated} evaluated · {c.fail} fail · {c.uncertain} uncertain · avg conf {pct(c.avg_conf, 0)}</div>
          </div>
        ))}
      </div>
      <div className="card">
        <h3>Rule outcomes</h3>
        {!comp.data ? <Loading /> : (
          <div className="table-wrap"><table>
            <thead><tr><th>Rule</th><th>Scope</th><th>Class</th><th>Error code</th><th>Evaluation</th><th>Evaluated</th><th>Pass</th><th>Fail</th><th>Uncertain</th><th>Pass rate</th></tr></thead>
            <tbody>{comp.data.by_rule.map((r: any) => (
              <tr key={r.rule_id + r.scope}><td className="mono">{r.rule_id}</td><td>{r.scope}</td><td>{r.class}</td><td className="mono small">{r.error_code ?? "-"}</td>
                <td><span className="chip">{r.evaluation}</span></td><td className="tnum">{r.evaluated}</td><td className="tnum">{r.pass}</td><td className="tnum">{r.fail}</td>
                <td className="tnum">{r.uncertain}</td><td><Badge value={(r.pass_rate ?? 1) >= 0.9 ? "PASS" : (r.pass_rate ?? 1) >= 0.6 ? "UNCERTAIN" : "FAIL"} label={pct(r.pass_rate, 0)} /></td></tr>))}</tbody>
          </table></div>
        )}
      </div>
      <div className="card">
        <h3>Document types processed</h3>
        <div className="sub">FR-034 accuracy monitoring - classification confidence, re-mapping and tamper score per type</div>
        {!docs.data ? <Loading /> : (
          <table><thead><tr><th>Document type</th><th>Documents</th><th>Avg classification confidence</th><th>Re-mapped</th><th>Avg tamper score</th><th>Avg time</th></tr></thead>
            <tbody>{docs.data.map((d) => (
              <tr key={d.doc_type_id}><td className="mono">{d.doc_type_id}</td><td className="tnum">{d.documents}</td><td className="tnum">{pct(d.avg_classification_confidence)}</td>
                <td className="tnum">{d.remapped}</td><td className="tnum">{d.avg_tamper_score?.toFixed?.(2) ?? "-"}</td><td className="tnum">{ms(d.avg_ms)}</td></tr>))}</tbody></table>
        )}
      </div>
    </>
  );
}

export function Audit() {
  const [action, setAction] = useState("");
  const ev = useApi<any[]>(`${API.adj}/v1/audit${qs({ action, limit: 300 })}`, [], 20000);
  const [verify, setVerify] = useState<any>(null);
  return (
    <>
      <Hero kicker="Tamper-evident, hash-chained audit trail (NFR-007, FR-031)" title="Audit"
            actions={<button className="btn light" onClick={async () => setVerify(await api(`${API.adj}/v1/audit/verify`))}>Verify chain</button>} />
      {verify ? <div className="note">Audit chain <Badge value={verify.valid ? "PASS" : "FAIL"} label={verify.valid ? "intact" : `broken at #${verify.broken_at}`} /> · {verify.checked} events checked</div> : null}
      <div className="card">
        <div className="row" style={{ marginBottom: 10 }}>
          <select value={action} onChange={(e) => setAction(e.target.value)} aria-label="Action">
            <option value="">All actions</option>{["auth.", "application.", "officer.", "sdf.", "user.", "client.", "settings.", "llm.", "keys."].map((a) => <option key={a} value={a}>{a}*</option>)}
          </select>
        </div>
        {!ev.data ? <Loading /> : (
          <div className="table-wrap"><table>
            <thead><tr><th>#</th><th>Time</th><th>Service</th><th>Actor</th><th>Action</th><th>Entity</th><th>Details</th><th>Hash</th></tr></thead>
            <tbody>{ev.data.map((e) => (
              <tr key={e.id}><td className="tnum">{e.id}</td><td className="small">{when(e.ts)}</td><td className="small">{e.service}</td><td>{e.actor}<div className="small muted">{e.actor_type}</div></td>
                <td><span className="chip">{e.action}</span></td>
                <td className="small">{e.entity_type === "application" ? <Link to={`/applications/${e.entity_id}`}>{e.entity_id?.slice(0, 8)}…</Link> : `${e.entity_type ?? ""} ${e.entity_id ?? ""}`}</td>
                <td className="small mono" style={{ maxWidth: 360, overflow: "hidden", textOverflow: "ellipsis" }}>{JSON.stringify(e.details)}</td>
                <td className="mono small muted">{e.hash.slice(0, 10)}</td></tr>))}</tbody>
          </table></div>
        )}
      </div>
    </>
  );
}

export function Playground() {
  const [file, setFile] = useState<File | null>(null);
  const [expected, setExpected] = useState("");
  const [busy, setBusy] = useState(false);
  const [res, setRes] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const lib = useApi<any>(`${API.sdf}/v1/catalog/doc-types`);
  const [tab, setTab] = useState("fields");
  const run = async () => {
    if (!file) return;
    setBusy(true);
    setErr(null);
    const fd = new FormData();
    fd.append("file", file);
    if (expected) fd.append("expected_doc_type", expected);
    try {
      setRes(await api(`${API.di}/v1/analyze/upload`, { method: "POST", body: fd }));
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setBusy(false);
    }
  };
  const DocViewerLazy = DocViewerImport;
  return (
    <>
      <Hero kicker="Document intelligence as a standalone service · classify, extract, verify" title="Document AI playground" />
      <div className="card">
        <div className="row">
          <label className="upload" style={{ flex: 1, cursor: "pointer" }}>
            <span>{file ? `${file.name} (${(file.size / 1024).toFixed(0)} KB)` : "Upload from device or drag (PDF, JPG, PNG, DOCX)"}</span>
            <input type="file" style={{ display: "none" }} onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
          </label>
          <select value={expected} onChange={(e) => setExpected(e.target.value)} aria-label="Expected type" style={{ maxWidth: 320 }}>
            <option value="">expected type (optional)</option>
            {(lib.data?.doc_types ?? []).map((d: any) => <option key={d.doc_type_id} value={d.doc_type_id}>{d.doc_type_id} · {d.name_en}</option>)}
          </select>
          <button className="btn" disabled={!file || busy} onClick={run}>{busy ? "Analysing…" : "Analyze with AI"}</button>
        </div>
        <ErrorBox error={err} />
      </div>
      {res ? (
        <div className="card">
          <div className="grid g4" style={{ marginBottom: 16 }}>
            <div><div className="muted small">Classified as</div><b>{res.classification?.doc_type_id}</b> ({pct(res.classification?.confidence)})
              <div className="small muted">{res.classification?.method}</div></div>
            <div><div className="muted small">Fields extracted</div><b>{res.summary?.fields_extracted}</b>
              <div className="small muted">missing: {(res.extraction?.mandatory_missing ?? []).join(", ") || "none"}</div></div>
            <div><div className="muted small">Authenticity</div><div className="small">tamper {res.tamper?.score} · QR {String(res.qr?.decoded)} · stamp {String(res.stamp?.present)} · signature {String(res.signature?.present)}</div></div>
            <div><div className="muted small">Processing</div><b>{ms(res.processing_ms)}</b><div className="small muted">{res.text_source} · {res.language?.language}</div></div>
          </div>
          <Tabs value={tab} onChange={setTab} tabs={[{ id: "fields", label: "Fields & evidence" }, { id: "agents", label: "Agents" }, { id: "raw", label: "Raw analysis" }]} />
          {tab === "fields" && <DocViewerLazy analysis={res} />}
          {tab === "agents" && (
            <table><tbody>{Object.entries(res.agents ?? {}).map(([k, v]: any) => (
              <tr key={k}><td className="mono">{k}</td><td><Badge value={v.status} /></td><td className="tnum">{ms(v.duration_ms)}</td><td className="small">{v.summary || v.error}</td></tr>))}</tbody></table>
          )}
          {tab === "raw" && <Json value={res} />}
        </div>
      ) : null}
    </>
  );
}

import DocViewerImport from "../components/DocViewer";
