import { useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { Badge, ErrorBox, Hero, Loading, ms, when } from "../components/ui";
import { API, qs, useApi } from "../lib/api";
import { useI18n } from "../lib/i18n";

export default function Applications() {
  const { t } = useI18n();
  const nav = useNavigate();
  const [sp, setSp] = useSearchParams();
  const [q, setQ] = useState(sp.get("q") ?? "");
  const filters = {
    status: sp.get("status") ?? "", decision: sp.get("decision") ?? "", service_id: sp.get("service_id") ?? "",
    department: sp.get("department") ?? "", q: sp.get("q") ?? "", limit: 50, offset: Number(sp.get("offset") ?? 0),
  };
  const res = useApi<any>(`${API.adj}/v1/applications${qs(filters)}`, [], 10000);
  const set = (k: string, v: string) => {
    const n = new URLSearchParams(sp);
    if (v) n.set(k, v);
    else n.delete(k);
    n.delete("offset");
    setSp(n);
  };
  return (
    <>
      <Hero kicker="Adjudication · complete traceability per application" title={t("Applications")} />
      <div className="card">
        <div className="row" style={{ marginBottom: 14 }}>
          <input placeholder={`${t("Search")}: request id, service, applicant`} value={q} onChange={(e) => setQ(e.target.value)}
                 onKeyDown={(e) => e.key === "Enter" && set("q", q)} style={{ minWidth: 300 }} />
          <select value={filters.decision} onChange={(e) => set("decision", e.target.value)} aria-label={t("Decision")}>
            <option value="">All decisions</option>{["APPROVE", "RETURN", "REFER", "REJECT"].map((d) => <option key={d}>{d}</option>)}
          </select>
          <select value={filters.status} onChange={(e) => set("status", e.target.value)} aria-label={t("Status")}>
            <option value="">All statuses</option>{["received", "processing", "decided", "officer_review", "closed", "failed"].map((d) => <option key={d}>{d}</option>)}
          </select>
          <select value={filters.department} onChange={(e) => set("department", e.target.value)} aria-label="Department">
            <option value="">All departments</option><option>Municipality</option><option>DED</option><option>TAD</option>
          </select>
          {filters.service_id ? <button className="btn ghost small" onClick={() => set("service_id", "")}>service: {filters.service_id} ✕</button> : null}
          <span className="muted small" style={{ marginInlineStart: "auto" }}>{res.data ? `${res.data.total} application(s)` : ""}</span>
        </div>
        <ErrorBox error={res.error} />
        {!res.data ? <Loading /> : (
          <div className="table-wrap">
            <table>
              <thead><tr><th>Request</th><th>{t("Service")}</th><th>{t("Applicant")}</th><th>Channel</th><th>{t("Decision")}</th><th>Mode</th>
                <th>Final</th><th>{t("Status")}</th><th>Time</th><th>{t("Submitted")}</th></tr></thead>
              <tbody>
                {res.data.items.map((a: any) => (
                  <tr key={a.id} className="click" onClick={() => nav(`/applications/${a.id}`)}>
                    <td className="mono">{a.request_id}</td>
                    <td><b>{a.service_id}</b><div className="small muted" style={{ maxWidth: 260 }}>{a.service_name}</div></td>
                    <td>{a.applicant?.establishment_name ?? a.applicant?.name_en}<div className="small muted">{a.applicant?.type}</div></td>
                    <td>{a.channel}</td>
                    <td><Badge value={a.decision} /></td><td className="small">{a.decision_mode ?? "-"}</td>
                    <td>{a.final_decision ? <Badge value={a.final_decision} /> : <span className="muted">-</span>}</td>
                    <td><Badge value={a.status} /></td><td className="tnum">{ms(a.processing_ms)}</td><td className="small">{when(a.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <div className="row" style={{ justifyContent: "flex-end", marginTop: 12 }}>
              <button className="btn ghost small" disabled={filters.offset === 0} onClick={() => { const n = new URLSearchParams(sp); n.set("offset", String(Math.max(0, filters.offset - 50))); setSp(n); }}>Previous</button>
              <button className="btn ghost small" disabled={filters.offset + 50 >= res.data.total} onClick={() => { const n = new URLSearchParams(sp); n.set("offset", String(filters.offset + 50)); setSp(n); }}>Next</button>
            </div>
          </div>
        )}
      </div>
    </>
  );
}
