import { Fragment, useMemo, useState } from "react";
import { useParams } from "react-router-dom";
import AgentFlow, { TraceTimeline } from "../components/AgentFlow";
import DocViewer from "../components/DocViewer";
import { Badge, Conf, ErrorBox, Hero, Json, Loading, ms, Tabs, when } from "../components/ui";
import { api, API, useApi } from "../lib/api";
import { hasRole } from "../lib/auth";
import { useI18n } from "../lib/i18n";

const CLASS_ORDER = ["C0", "C1", "C2", "C3", "C4", "C5", "C6", "C7"];

export default function ApplicationDetail() {
  const { id } = useParams();
  const { t, lang } = useI18n();
  const [tab, setTab] = useState("summary");
  const det = useApi<any>(`${API.adj}/v1/applications/${id}`);
  const trace = useApi<any>(tab === "flow" || tab === "trace" ? `${API.adj}/v1/applications/${id}/trace` : null, [tab]);
  const ledger = useApi<any>(tab === "ledger" ? `${API.adj}/v1/applications/${id}/ledger` : null, [tab]);
  if (det.error) return <ErrorBox error={det.error} />;
  if (!det.data) return <Loading />;
  const { application: a, attachments, rule_results: rr, officer_tasks, officer_actions, webhooks, ledger: lv, decision } = det.data;
  return (
    <>
      <Hero kicker={`${a.service_id} · ${a.department ?? ""} · AI level ${a.ai_level ?? "-"} · STP ${a.stp_eligible ?? "-"}`} title={a.service_name ?? a.service_id}
            actions={<div className="row"><Badge value={a.decision} /><Badge value={a.status} /></div>}>
        <span className="mono">{a.request_id}</span> · submitted {when(a.created_at)} via {a.channel} · SDF {a.sdf_version ?? "-"} · {ms(a.processing_ms)}
      </Hero>
      <div className="card">
        <Tabs value={tab} onChange={setTab} tabs={[
          { id: "summary", label: "Summary" }, { id: "documents", label: `${t("Documents")} (${attachments.length})` },
          { id: "rules", label: `${t("Rules")} (${rr.length})` }, { id: "flow", label: t("Agent flow") }, { id: "trace", label: t("Timeline") },
          { id: "ledger", label: t("Evidence ledger") }, { id: "officer", label: "Officer & events" }, { id: "response", label: "API response" },
        ]} />
        {tab === "summary" && <Summary a={a} rr={rr} attachments={attachments} lv={lv} decision={decision} lang={lang} onDone={det.reload} tasks={officer_tasks} />}
        {tab === "documents" && <Documents attachments={attachments} />}
        {tab === "rules" && <Rules rr={rr} lang={lang} />}
        {tab === "flow" && (trace.data ? <Flow trace={trace.data} attachments={attachments} /> : <Loading what="Loading trace" />)}
        {tab === "trace" && (trace.data ? <TraceTimeline spans={trace.data.spans} /> : <Loading what="Loading trace" />)}
        {tab === "ledger" && (ledger.data ? <Ledger data={ledger.data} /> : <Loading />)}
        {tab === "officer" && <Officer tasks={officer_tasks} actions={officer_actions} webhooks={webhooks} />}
        {tab === "response" && <Json value={decision} />}
      </div>
    </>
  );
}

function Summary({ a, rr, attachments, lv, decision, lang, onDone, tasks }: any) {
  const byClass = useMemo(() => {
    const m: Record<string, Record<string, number>> = {};
    rr.forEach((r: any) => {
      m[r.class] ??= { PASS: 0, FAIL: 0, UNCERTAIN: 0, NOT_APPLICABLE: 0 };
      m[r.class][r.status]++;
    });
    return m;
  }, [rr]);
  const failing = rr.filter((r: any) => r.status === "FAIL" || r.status === "UNCERTAIN");
  const pendingTask = tasks.find((x: any) => x.status === "open" || x.status === "assigned");
  return (
    <div className="stack" style={{ gap: 20 }}>
      <div className="grid g4">
        <div className="card stat" style={{ boxShadow: "none", border: "1px solid var(--line)" }}>
          <div className="label">Engine decision</div><div className="value"><Badge value={a.decision} /></div>
          <div className="hint">mode: {a.decision_mode} {a.priority ? `· priority ${a.priority}` : ""}</div>
        </div>
        <div className="card stat" style={{ boxShadow: "none", border: "1px solid var(--line)" }}>
          <div className="label">Final decision</div><div className="value">{a.final_decision ? <Badge value={a.final_decision} /> : <span className="muted">pending</span>}</div>
          <div className="hint">{a.final_by ? `by ${a.final_by} · ${when(a.final_at)}` : a.officer_queue?.queue ?? ""}</div>
        </div>
        <div className="card stat" style={{ boxShadow: "none", border: "1px solid var(--line)" }}>
          <div className="label">Decision confidence</div><div className="value"><Conf v={a.confidence} /></div><div className="hint">{failing.length} failed / uncertain rule(s)</div>
        </div>
        <div className="card stat" style={{ boxShadow: "none", border: "1px solid var(--line)" }}>
          <div className="label">Evidence ledger</div><div className="value"><Badge value={lv.valid ? "PASS" : "FAIL"} label={lv.valid ? "chain intact" : "chain broken"} /></div>
          <div className="hint">{lv.entries} hash-chained entries</div>
        </div>
      </div>
      {a.error ? <div className="err">Processing error: {a.error}</div> : null}
      <div className="grid g2">
        <div>
          <h3 style={{ marginBottom: 10 }}>Applicant & application data</h3>
          <div className="kv">
            {Object.entries(a.applicant).filter(([, v]) => v).map(([k, v]) => [<div key={k}>{k}</div>, <div key={k + "v"}>{String(v)}</div>])}
            {Object.entries(a.application_data).map(([k, v]) => [<div key={k} className="mono">{k}</div>, <div key={k + "v"}>{String(v)}</div>])}
          </div>
        </div>
        <div>
          <h3 style={{ marginBottom: 10 }}>Check classes</h3>
          <table>
            <thead><tr><th>Class</th><th>Pass</th><th>Fail</th><th>Uncertain</th><th>N/A</th></tr></thead>
            <tbody>{CLASS_ORDER.filter((c) => byClass[c]).map((c) => (
              <tr key={c}><td>{c}</td><td className="tnum">{byClass[c].PASS}</td><td className="tnum">{byClass[c].FAIL}</td><td className="tnum">{byClass[c].UNCERTAIN}</td>
                <td className="tnum muted">{byClass[c].NOT_APPLICABLE}</td></tr>))}</tbody>
          </table>
        </div>
      </div>
      <div>
        <h3 style={{ marginBottom: 10 }}>{lang === "ar" ? "رسائل مقدم الطلب" : "Applicant messages (bilingual, FR-019)"}</h3>
        {(a.messages ?? []).length ? (a.messages as any[]).map((m, i) => (
          <div key={i} className="card" style={{ boxShadow: "none", border: "1px solid var(--line)", marginBottom: 8, padding: 14 }}>
            <div className="row between"><span className="mono small">{m.error_code} · {m.rule_id ?? ""} {m.doc_role ? `· ${m.doc_role}` : ""}</span><Badge value={m.outcome} /></div>
            <div style={{ marginTop: 6 }}>{m.message_en}</div>
            <div className="rtl" style={{ marginTop: 4 }}>{m.message_ar}</div>
          </div>
        )) : <div className="muted">No applicant messages.</div>}
      </div>
      <div>
        <h3 style={{ marginBottom: 10 }}>Failed & uncertain rules</h3>
        <RulesTable rows={failing} lang={lang} />
      </div>
      {pendingTask && hasRole("approver") ? <OfficerPanel app={a} task={pendingTask} onDone={onDone} /> : null}
      <div className="muted small">Attachments: {attachments.map((x: any) => `${x.effective_role ?? x.slot_role} (${x.doc_type_id ?? "?"})`).join(" · ")}</div>
    </div>
  );
}

function OfficerPanel({ app, task, onDone }: any) {
  const { t } = useI18n();
  const [reason, setReason] = useState("");
  const [decision, setDecision] = useState("APPROVE");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const act = async (action: string) => {
    setBusy(true);
    setErr(null);
    try {
      await api(`${API.adj}/v1/applications/${app.id}/officer-decision`, { method: "POST", json: { action, decision: action === "override" ? decision : undefined, reason } });
      onDone();
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="card" style={{ border: "1.5px solid var(--navy-3)", boxShadow: "none" }}>
      <h3>Officer decision · {task.queue}</h3>
      <div className="sub">Engine recommendation: <Badge value={task.recommended_decision} /> ({task.reason.replace(/_/g, " ")}) · due {when(task.due_at)}</div>
      <label className="field">{t("Reason")} (mandatory for override / request information)
        <textarea value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Explain the decision - recorded in the evidence ledger and audit trail" />
      </label>
      <div className="row" style={{ marginTop: 12 }}>
        <button className="btn" disabled={busy || app.decision === "REFER"} onClick={() => act("confirm")}>{t("Confirm")} {app.decision}</button>
        <select value={decision} onChange={(e) => setDecision(e.target.value)} aria-label="Override decision">
          <option>APPROVE</option><option>RETURN</option><option>REJECT</option>
        </select>
        <button className="btn ghost" disabled={busy} onClick={() => act("override")}>{t("Override")}</button>
        <button className="btn ghost" disabled={busy} onClick={() => act("request_info")}>{t("Request information")}</button>
      </div>
      <ErrorBox error={err} />
    </div>
  );
}

function RulesTable({ rows, lang }: { rows: any[]; lang: string }) {
  const [open, setOpen] = useState<number | null>(null);
  if (!rows.length) return <div className="muted">None.</div>;
  return (
    <div className="table-wrap">
      <table>
        <thead><tr><th>Rule</th><th>Class</th><th>Document</th><th>Status</th><th>On fail</th><th>Confidence</th><th>Error</th><th>Evaluation</th><th>Reason / message</th></tr></thead>
        <tbody>
          {rows.map((r) => (
            <Fragment key={r.id}>
              <tr className="click" onClick={() => setOpen(open === r.id ? null : r.id)}>
                <td className="mono">{r.rule_id}<span className="muted small"> v{r.rule_version}</span></td><td>{r.class}</td>
                <td className="small">{r.doc_role ?? "-"}</td><td><Badge value={r.status} /></td><td className="small">{r.outcome_on_fail ?? "-"}</td>
                <td><Conf v={r.confidence} /></td><td className="mono small">{r.error_code ?? ""}</td><td><span className="chip">{r.evaluation}</span></td>
                <td className="small" style={{ maxWidth: 380 }}>{(lang === "ar" ? r.message_ar : r.message_en) || r.reason || ""}</td>
              </tr>
              {open === r.id ? (
                <tr key={r.id + "e"}><td colSpan={9}><b className="small">Evidence</b><Json value={r.evidence} />{r.reason ? <div className="small muted">reason: {r.reason}</div> : null}</td></tr>
              ) : null}
            </Fragment>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Rules({ rr, lang }: { rr: any[]; lang: string }) {
  const [filter, setFilter] = useState("issues");
  const rows = rr.filter((r) => filter === "all" || (filter === "issues" ? ["FAIL", "UNCERTAIN"].includes(r.status) : filter === "service" ? r.scope === "service" : r.status === "PASS"));
  return (
    <>
      <div className="pill-tabs" style={{ marginBottom: 12 }}>
        {[["issues", "Failed / uncertain"], ["service", "Service rules"], ["pass", "Passed"], ["all", "All"]].map(([k, l]) => (
          <button key={k} className={filter === k ? "on" : ""} onClick={() => setFilter(k)}>{l}</button>
        ))}
      </div>
      <RulesTable rows={rows} lang={lang} />
    </>
  );
}

function Documents({ attachments }: { attachments: any[] }) {
  const [sel, setSel] = useState(0);
  const a = attachments[sel];
  if (!a) return <div className="empty">No attachments (data-only service).</div>;
  const an = a.analysis ?? {};
  return (
    <div className="stack" style={{ gap: 16 }}>
      <div className="row">
        {attachments.map((x, i) => (
          <button key={x.id} className={`btn small ${i === sel ? "" : "ghost"}`} onClick={() => setSel(i)}>
            {x.effective_role ?? x.slot_role}{x.effective_role && x.effective_role !== x.slot_role ? " ↺" : ""}
          </button>
        ))}
      </div>
      <div className="grid g4">
        <div><div className="muted small">File</div><b>{a.file_name}</b><div className="small muted">{an.file?.format} · {an.file?.pages} page(s) · {((a.size_bytes ?? 0) / 1024).toFixed(0)} KB</div></div>
        <div><div className="muted small">Classified as</div><b>{a.doc_type_id ?? "-"}</b> <Conf v={a.classification_confidence} />
          <div className="small muted">{an.classification?.method} {a.effective_role !== a.slot_role ? `· re-mapped from ${a.slot_role}` : ""}</div></div>
        <div><div className="muted small">Text / OCR</div><b>{an.text_source ?? "-"}</b> <Conf v={an.ocr_confidence} /><div className="small muted">language {an.language?.language}</div></div>
        <div><div className="muted small">Verification</div>
          <div className="small">{an.verification?.verify_method ?? "-"} {an.verification?.digital_uaq ? `· Digital UAQ: ${an.verification.digital_uaq.status}` : ""}</div>
          <div className="small muted">issuer: {an.verification?.issuer?.name ?? "-"}</div></div>
      </div>
      <DocViewer analysis={an} />
      <details><summary className="small muted" style={{ cursor: "pointer" }}>Document-intelligence agents and raw analysis</summary>
        <table style={{ marginTop: 8 }}><tbody>{Object.entries(an.agents ?? {}).map(([k, v]: any) => (
          <tr key={k}><td className="mono">{k}</td><td><Badge value={v.status} /></td><td className="tnum">{ms(v.duration_ms)}</td><td className="small">{v.summary || v.error}</td></tr>
        ))}</tbody></table>
        <Json value={{ quality: an.quality, tamper: an.tamper, qr: an.qr, stamp: an.stamp, signature: an.signature, verification: an.verification, parts: an.parts }} />
      </details>
    </div>
  );
}

function Flow({ trace, attachments }: { trace: any; attachments: any[] }) {
  const [view, setView] = useState("adjudication");
  const g = trace.graphs;
  return (
    <div className="stack" style={{ gap: 12 }}>
      <div className="row">
        <div className="pill-tabs">
          <button className={view === "adjudication" ? "on" : ""} onClick={() => setView("adjudication")}>Adjudication</button>
          {attachments.map((a: any) => (
            <button key={a.attachment_id} className={view === a.attachment_id ? "on" : ""} onClick={() => setView(a.attachment_id)}>
              Doc AI · {a.effective_role ?? a.slot_role}
            </button>
          ))}
        </div>
        <span className="muted small">{trace.spans.length} spans · trace {trace.trace_id?.slice(0, 12)}…</span>
      </div>
      {view === "adjudication" ? <AgentFlow graph={g.adjudication} spans={trace.spans} />
        : g.document_intelligence ? <AgentFlow graph={g.document_intelligence} spans={trace.spans} scopeDoc={view} /> : <div className="empty">Pipeline definition unavailable</div>}
    </div>
  );
}

function Ledger({ data }: { data: any }) {
  return (
    <div className="stack">
      <div className="note">
        Every entry stores SHA-256(previous hash + entry type + canonical payload). Verification: <Badge value={data.verification.valid ? "PASS" : "FAIL"}
        label={data.verification.valid ? `intact (${data.verification.entries} entries)` : `broken at #${data.verification.broken_at_seq}`} />
        {data.verification.head ? <span className="mono small"> head {data.verification.head.slice(0, 16)}…</span> : null}
      </div>
      {data.entries.map((e: any) => (
        <details key={e.seq} className="ledger-entry">
          <summary style={{ cursor: "pointer" }} className="row between">
            <span><b>#{e.seq} {e.entry_type}</b> <span className="muted small">by {e.actor} · {when(e.created_at)}</span></span>
            <span className="mono small muted">{e.hash.slice(0, 20)}…</span>
          </summary>
          <div className="small muted mono">prev {e.prev_hash}</div>
          <Json value={e.payload} />
        </details>
      ))}
    </div>
  );
}

function Officer({ tasks, actions, webhooks }: any) {
  return (
    <div className="grid g2">
      <div>
        <h3 style={{ marginBottom: 10 }}>Officer tasks (HITL)</h3>
        {tasks.length ? tasks.map((x: any) => (
          <div key={x.id} className="card" style={{ boxShadow: "none", border: "1px solid var(--line)", marginBottom: 8, padding: 12 }}>
            <div className="row between"><b>{x.queue}</b><Badge value={x.status} /></div>
            <div className="small muted">{x.reason} · recommended {x.recommended_decision} · priority {x.priority} · due {when(x.due_at)}</div>
            {x.final_decision ? <div className="small">final <Badge value={x.final_decision} /> by {x.assigned_to} - {x.comment}</div> : null}
          </div>
        )) : <div className="muted">No officer task (straight-through).</div>}
        <h3 style={{ margin: "16px 0 10px" }}>Officer actions</h3>
        {actions.length ? <table><tbody>{actions.map((x: any) => (
          <tr key={x.id}><td>{when(x.created_at)}</td><td>{x.actor}</td><td><span className="chip">{x.action}</span></td>
            <td>{x.from_decision} → {x.to_decision}</td><td className="small">{x.reason}</td></tr>))}</tbody></table> : <div className="muted">None.</div>}
      </div>
      <div>
        <h3 style={{ marginBottom: 10 }}>Webhook events (FR-027)</h3>
        {webhooks.length ? <table><thead><tr><th>Event</th><th>Status</th><th>Attempts</th><th>HTTP</th><th>Created</th></tr></thead><tbody>
          {webhooks.map((w: any) => (
            <tr key={w.event_id}><td className="small">{w.event_type}<div className="mono small muted">{w.event_id}</div></td><td><Badge value={w.status} /></td>
              <td className="tnum">{w.attempts}</td><td>{w.last_status ?? "-"}</td><td className="small">{when(w.created_at)}</td></tr>))}
        </tbody></table> : <div className="muted">No callback_url on this application.</div>}
      </div>
    </div>
  );
}
