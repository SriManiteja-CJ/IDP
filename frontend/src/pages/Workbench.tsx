import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { Badge, Conf, ErrorBox, Hero, Loading, when } from "../components/ui";
import { api, API, qs, useApi } from "../lib/api";
import { hasRole, session } from "../lib/auth";
import { useI18n } from "../lib/i18n";

export default function Workbench() {
  const { t } = useI18n();
  const nav = useNavigate();
  const [status, setStatus] = useState("open");
  const [mine, setMine] = useState(false);
  const q = useApi<any[]>(`${API.adj}/v1/officer/queue${qs({ status, mine })}`, [], 10000);
  const stats = useApi<any>(`${API.adj}/v1/analytics/officers`, [], 30000);
  const claim = async (id: string) => {
    await api(`${API.adj}/v1/officer/tasks/${id}/claim`, { method: "POST" });
    q.reload();
  };
  const u = session()?.user;
  return (
    <>
      <Hero kicker="Human-in-the-loop (FR-017 / FR-018)" title={t("Officer workbench")}>
        Referred cases and recommended decisions for your services: {u?.services.join(", ") || "-"}
      </Hero>
      <div className="grid g3">
        {(stats.data?.queues ?? []).slice(0, 6).map((x: any) => (
          <div key={x.queue + x.priority} className="card stat">
            <div className="label">{x.queue} · {x.priority}</div><div className="value">{x.open}</div>
            <div className="hint">{x.overdue} overdue · oldest {when(x.oldest)}</div>
          </div>
        ))}
      </div>
      <div className="card">
        <div className="row between" style={{ marginBottom: 12 }}>
          <div className="pill-tabs">
            {[["open", "Open"], ["done", "Completed"], ["all", "All"]].map(([k, l]) => (
              <button key={k} className={status === k ? "on" : ""} onClick={() => setStatus(k)}>{l}</button>
            ))}
          </div>
          <label className="row small"><input type="checkbox" checked={mine} onChange={(e) => setMine(e.target.checked)} /> assigned to me</label>
        </div>
        <ErrorBox error={q.error} />
        {!q.data ? <Loading /> : (
          <div className="table-wrap">
            <table>
              <thead><tr><th>Priority</th><th>Request</th><th>Service</th><th>Applicant</th><th>Recommendation</th><th>Reason</th><th>Confidence</th>
                <th>Assigned</th><th>Due</th><th /></tr></thead>
              <tbody>
                {q.data.map((x) => (
                  <tr key={x.id} className="click" onClick={() => nav(`/applications/${x.application_id}`)}>
                    <td><Badge value={x.priority === "high" ? "REJECT" : x.priority === "medium" ? "REFER" : "NOT_APPLICABLE"} label={x.priority} /></td>
                    <td className="mono">{x.request_id}</td><td><b>{x.service_id}</b><div className="small muted">{x.service_name}</div></td>
                    <td>{x.applicant?.establishment_name ?? x.applicant?.name_en}</td>
                    <td><Badge value={x.recommended_decision} /></td><td className="small">{x.reason.replace(/_/g, " ")}</td><td><Conf v={x.confidence} /></td>
                    <td className="small">{x.assigned_to ?? "-"}</td><td className="small">{when(x.due_at)}</td>
                    <td onClick={(e) => e.stopPropagation()}>
                      {x.status === "open" && hasRole("approver") ? <button className="btn small" onClick={() => claim(x.id)}>Claim</button> : <Badge value={x.status} />}
                    </td>
                  </tr>
                ))}
                {!q.data.length ? <tr><td colSpan={10} className="empty">Queue is empty.</td></tr> : null}
              </tbody>
            </table>
          </div>
        )}
      </div>
      {stats.data?.officers?.length ? (
        <div className="card"><h3>Officer activity (30 days)</h3>
          <table><thead><tr><th>Officer</th><th>Confirmed</th><th>Overridden</th><th>Requested info</th></tr></thead>
            <tbody>{stats.data.officers.map((o: any) => <tr key={o.actor}><td>{o.actor}</td><td>{o.confirmed}</td><td>{o.overridden}</td><td>{o.requested_info}</td></tr>)}</tbody></table>
        </div>
      ) : null}
    </>
  );
}
