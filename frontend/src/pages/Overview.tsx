import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { DailyStack, DecisionBars, SimpleBars } from "../components/charts";
import { Badge, ErrorBox, Hero, Loading, ms, num, pct, Stat } from "../components/ui";
import { API, qs, useApi } from "../lib/api";
import { useI18n } from "../lib/i18n";

const CLASS_NAMES: Record<string, string> = {
  C0: "C0 Intake", C1: "C1 Completeness", C2: "C2 Classification", C3: "C3 Extraction", C4: "C4 Authenticity",
  C5: "C5 Validity", C6: "C6 Consistency", C7: "C7 Business rules",
};

export default function Overview() {
  const { t } = useI18n();
  const nav = useNavigate();
  const [days, setDays] = useState(30);
  const [dept, setDept] = useState("");
  const q = qs({ days, department: dept });
  const ov = useApi<any>(`${API.adj}/v1/analytics/overview${q}`, [], 15000);
  const ts = useApi<any[]>(`${API.adj}/v1/analytics/timeseries${q}`, [], 30000);
  const comp = useApi<any>(`${API.adj}/v1/analytics/compliance${qs({ days })}`, [], 30000);
  const codes = useApi<any[]>(`${API.adj}/v1/analytics/reason-codes${q}`, [], 30000);
  const svcs = useApi<any[]>(`${API.adj}/v1/analytics/services${q}`, [], 30000);
  const sdf = useApi<any>(`${API.sdf}/v1/stats`);
  const o = ov.data;
  const decisions = o
    ? [
        { decision: "APPROVE", label: t("Approve"), count: o.approve ?? 0 },
        { decision: "RETURN", label: t("Return"), count: o.return ?? 0 },
        { decision: "REFER", label: t("Refer"), count: o.refer ?? 0 },
        { decision: "REJECT", label: t("Reject"), count: o.reject ?? 0 },
      ]
    : [];
  return (
    <>
      <Hero kicker="Digital Umm Al Quwain · Intelligent Document Processing" title={t("Overview")}
            actions={
              <div className="row">
                <select value={dept} onChange={(e) => setDept(e.target.value)} aria-label="Department" style={{ background: "rgba(255,255,255,.15)", color: "#fff" }}>
                  <option value="">All departments</option><option value="Municipality">Municipality</option><option value="DED">Economy (DED)</option>
                  <option value="TAD">Tourism (TAD)</option>
                </select>
                <div className="pill-tabs">
                  {[1, 7, 30, 90].map((d) => <button key={d} className={days === d ? "on" : ""} onClick={() => setDays(d)}>{d === 1 ? "24h" : `${d}d`}</button>)}
                </div>
              </div>
            }>
        {sdf.data ? (
          <span>SDF release <b>{sdf.data.release}</b> · {sdf.data.services} services · {sdf.data.documents} document slots · {sdf.data.rules} service rules
            ({sdf.data.rules_dsl} deterministic, {sdf.data.rules - sdf.data.rules_dsl} LLM-judged) + 33 global rules</span>
        ) : null}
      </Hero>
      <ErrorBox error={ov.error} />
      {!o ? <Loading /> : (
        <div className="grid g4">
          <Stat label="Applications" value={num(o.applications)} hint={`${num(o.in_progress)} in progress · ${num(o.failed)} failed`} />
          <Stat label="Straight-through (STP) approvals" value={pct(o.stp_rate)} hint={`automation ${pct(o.automation_rate)} of all decisions`} />
          <Stat label="Avg decision time" value={ms(o.avg_processing_ms)} hint={`p95 ${ms(o.p95_processing_ms)} · target ≤ 10 s (NFR-001)`} />
          <Stat label="Awaiting officer" value={num(o.pending_officer)} hint={`override rate ${pct(o.override_rate)} of ${num(o.officer_decisions)} officer decisions`} />
          <Stat label="Documents analysed" value={num(o.documents)} hint={`avg ${ms(o.avg_document_ms)} per document · target ≤ 2.5 s`} />
          <Stat label="Avg classification confidence" value={pct(o.avg_classification_confidence)} hint="threshold P01 = 85%" />
          <Stat label="Avg decision confidence" value={pct(o.avg_confidence)} hint="minimum of the decisive rule confidences" />
          <Stat label="Officer decisions" value={num(o.officer_decisions)} hint={`${num(o.overrides)} overrides (reason mandatory)`} />
        </div>
      )}
      <div className="grid g2">
        <div className="card">
          <h3>Decisions</h3>
          <div className="sub">Engine outcome per application · precedence REJECT &gt; REFER &gt; RETURN &gt; APPROVE</div>
          {o ? <DecisionBars data={decisions} /> : <Loading />}
        </div>
        <div className="card">
          <h3>Daily volume by decision</h3>
          <div className="sub">RPT-001 daily operations</div>
          {ts.data ? <DailyStack data={ts.data.map((r) => ({ ...r, day: new Date(r.day).toLocaleDateString(undefined, { month: "short", day: "numeric" }) }))} /> : <Loading />}
        </div>
        <div className="card">
          <h3>Compliance pass rate by check class</h3>
          <div className="sub">Share of evaluated rules that passed (C0-C7, BRD 10.6)</div>
          {comp.data ? (
            <SimpleBars data={comp.data.by_class.map((c: any) => ({ cls: CLASS_NAMES[c.class] ?? c.class, rate: c.pass_rate ?? 0 }))}
                        x="cls" y="rate" vertical height={280} format={(v) => `${Math.round(v * 100)}%`} />
          ) : <Loading />}
        </div>
        <div className="card">
          <h3>Top reason codes</h3>
          <div className="sub">RPT-003 failed / uncertain rules by error code</div>
          {codes.data ? (
            codes.data.length ? <SimpleBars data={codes.data.slice(0, 10).map((c) => ({ code: c.error_code, n: c.occurrences }))} x="code" y="n" vertical height={280} />
              : <div className="empty">No failed rules in this window.</div>
          ) : <Loading />}
        </div>
      </div>
      <div className="card">
        <h3>Services</h3>
        <div className="sub">Volume, outcomes and automation per service</div>
        <div className="table-wrap">
          <table>
            <thead><tr><th>Service</th><th>Department</th><th>AI level</th><th>Applications</th><th>Approve</th><th>Return</th><th>Refer</th><th>Reject</th>
              <th>Automated</th><th>Overridden</th><th>Avg time</th></tr></thead>
            <tbody>
              {(svcs.data ?? []).map((s) => (
                <tr key={s.service_id} className="click" onClick={() => nav(`/applications?service_id=${encodeURIComponent(s.service_id)}`)}>
                  <td><b>{s.service_id}</b><div className="small muted">{s.service_name}</div></td>
                  <td>{s.department}</td><td>{s.ai_level}</td><td className="tnum">{s.applications}</td>
                  <td className="tnum">{s.approve}</td><td className="tnum">{s.return}</td><td className="tnum">{s.refer}</td><td className="tnum">{s.reject}</td>
                  <td className="tnum">{pct(s.auto / Math.max(s.applications, 1), 0)}</td><td className="tnum">{s.overridden}</td><td className="tnum">{ms(s.avg_ms)}</td>
                </tr>
              ))}
              {svcs.data && !svcs.data.length ? <tr><td colSpan={11} className="empty">No applications yet - submit one from "New application".</td></tr> : null}
            </tbody>
          </table>
        </div>
      </div>
      {comp.data ? (
        <div className="card">
          <h3>Rules most often failing</h3>
          <div className="table-wrap">
            <table>
              <thead><tr><th>Rule</th><th>Scope</th><th>Class</th><th>Evaluation</th><th>Evaluated</th><th>Pass</th><th>Fail</th><th>Uncertain</th><th>Pass rate</th></tr></thead>
              <tbody>
                {comp.data.by_rule.slice(0, 15).map((r: any) => (
                  <tr key={r.rule_id + r.scope}>
                    <td className="mono">{r.rule_id}</td><td>{r.scope}</td><td>{r.class}</td><td><span className="chip">{r.evaluation}</span></td>
                    <td className="tnum">{r.evaluated}</td><td className="tnum">{r.pass}</td><td className="tnum">{r.fail}</td><td className="tnum">{r.uncertain}</td>
                    <td><Badge value={(r.pass_rate ?? 1) >= 0.9 ? "PASS" : (r.pass_rate ?? 1) >= 0.6 ? "UNCERTAIN" : "FAIL"} label={pct(r.pass_rate, 0)} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      ) : null}
    </>
  );
}
