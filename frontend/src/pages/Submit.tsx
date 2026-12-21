import { useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { Badge, ErrorBox, Hero, Loading } from "../components/ui";
import { api, API, useApi } from "../lib/api";

async function toB64(f: File): Promise<string> {
  const buf = new Uint8Array(await f.arrayBuffer());
  let s = "";
  for (let i = 0; i < buf.length; i += 0x8000) s += String.fromCharCode(...buf.subarray(i, i + 0x8000));
  return btoa(s);
}

/** Admin console form that mimics a Digital UAQ submission for any service in the SDF (dynamic from the definition). */
export default function Submit() {
  const nav = useNavigate();
  const list = useApi<any[]>(`${API.sdf}/v1/releases/current/service`);
  const [sid, setSid] = useState("");
  const svc = useApi<any>(sid ? `${API.sdf}/v1/releases/current/service/${encodeURIComponent(sid)}` : null, [sid]);
  const [applicant, setApplicant] = useState<any>({ type: "Individual", name_en: "", name_ar: "", emirates_id: "", trade_license_no: "", establishment_name: "" });
  const [data, setData] = useState<Record<string, string>>({});
  const [files, setFiles] = useState<Record<string, File | undefined>>({});
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const s = svc.data?.service_id === sid ? svc.data : null;
  const services = useMemo(() => (list.data ?? []).sort((a, b) => a.service_id.localeCompare(b.service_id)), [list.data]);
  const submit = async () => {
    setBusy(true);
    setErr(null);
    try {
      const attachments = [];
      for (const d of s.documents) {
        const f = files[d.role];
        if (!f) continue;
        attachments.push({ attachment_id: `${d.role}-1`, slot_role: d.role, file_name: f.name, mime_type: f.type || "application/octet-stream",
                           size_bytes: f.size, content_base64: await toB64(f) });
      }
      const body = {
        request_id: `CONSOLE-${Date.now()}`, service_id: s.service_id, submission_date: new Date().toISOString(), channel: "portal",
        applicant: Object.fromEntries(Object.entries(applicant).filter(([, v]) => v !== "")), application_data: data, attachments,
      };
      const r = await api(`${API.adj}/v1/applications?wait=true`, { method: "POST", json: body });
      nav(`/applications/${r.application_id}`);
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      <Hero kicker="Digital UAQ integration console (INT-01) · the form is generated from the service definition" title="New application" />
      <div className="card">
        <h3>Service</h3>
        <ErrorBox error={list.error} />
        {list.loading && !list.data ? <Loading /> : list.error ? null : (
          <select value={sid} onChange={(e) => { setSid(e.target.value); setData({}); setFiles({}); }} style={{ width: "100%" }} aria-label="Service">
            <option value="">Select a service…</option>
            {services.map((x) => <option key={x.service_id} value={x.service_id}>{x.service_id} · {x.name_en} ({x.department})</option>)}
          </select>
        )}
        {sid && svc.error ? <ErrorBox error={svc.error} /> : null}
        {sid && !s && !svc.error ? <Loading /> : null}
        {s ? <div className="sub" style={{ marginTop: 10 }}>{s.purpose} · applicant: {s.applicant_types} · AI {s.ai_level} · STP {s.stp_eligible}</div> : null}
      </div>
      {s ? (
        <>
          <div className="card">
            <h3>Applicant Details</h3>
            <div className="grid g3">
              <label className="field">Applicant type
                <select value={applicant.type} onChange={(e) => setApplicant({ ...applicant, type: e.target.value })}><option>Individual</option><option>Establishment</option></select></label>
              {["name_en", "name_ar", "emirates_id", "passport_no", "date_of_birth", "nationality", ...(applicant.type === "Establishment" ? ["trade_license_no", "establishment_name"] : [])].map((k) => (
                <label key={k} className="field">{k.replace(/_/g, " ")}
                  <input value={applicant[k] ?? ""} onChange={(e) => setApplicant({ ...applicant, [k]: e.target.value })} dir={k === "name_ar" ? "rtl" : undefined} /></label>
              ))}
            </div>
          </div>
          <div className="card">
            <h3>Application data</h3>
            <div className="grid g3">
              {s.application_data.map((f: any) => (
                <label key={f.key} className="field">{f.label_en || f.key}{f.mandatory ? " *" : ""}
                  {f.type === "list" && f.options?.length ? (
                    <select value={data[f.key] ?? ""} onChange={(e) => setData({ ...data, [f.key]: e.target.value })}>
                      <option value="" />{f.options.map((o: string) => <option key={o}>{o}</option>)}</select>
                  ) : f.type === "boolean" ? (
                    <select value={data[f.key] ?? ""} onChange={(e) => setData({ ...data, [f.key]: e.target.value })}><option value="" /><option>yes</option><option>no</option></select>
                  ) : (
                    <input type={f.type === "date" ? "date" : f.type === "number" ? "number" : "text"} value={data[f.key] ?? ""} onChange={(e) => setData({ ...data, [f.key]: e.target.value })} />
                  )}
                </label>
              ))}
            </div>
          </div>
          <div className="card">
            <h3>Upload Mandatory Document</h3>
            <div className="grid g2">
              {s.documents.map((d: any) => (
                <label key={d.role} className="field">{d.label_en} <span className="muted">({d.requirement}{d.condition_text ? ` · ${d.condition_text}` : ""})</span>
                  <span className="upload" style={{ cursor: "pointer" }}>
                    <span>{files[d.role] ? <><Badge value="PASS" label="attached" /> {files[d.role]!.name}</> : "Upload from device or Drag"}</span>
                    <input type="file" style={{ display: "none" }} onChange={(e) => setFiles({ ...files, [d.role]: e.target.files?.[0] })} />
                  </span>
                </label>
              ))}
              {!s.documents.length ? <div className="muted">Data-only service - no attachments.</div> : null}
            </div>
            <ErrorBox error={err} />
            <div className="row" style={{ justifyContent: "flex-end", marginTop: 16 }}>
              <button className="btn ghost" onClick={() => nav(-1)}>Cancel</button>
              <button className="btn" disabled={busy} onClick={submit}>{busy ? "Analyzing…" : "Analyze with AI"}</button>
            </div>
          </div>
        </>
      ) : null}
    </>
  );
}
