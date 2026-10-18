import { useEffect, useState } from "react";
import { API, blobUrl } from "../lib/api";
import { Badge, Conf } from "./ui";

/** Rendered page with evidence boxes for the extracted fields (FR-018: extracted values with document highlights). */
export default function DocViewer({ analysis }: { analysis: any }) {
  const pages: number = analysis?.page_images?.length ?? 0;
  const [page, setPage] = useState(1);
  const [url, setUrl] = useState<string | null>(null);
  const [sel, setSel] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    let u: string | null = null;
    setUrl(null);
    if (!analysis?.analysis_id || !pages) return;
    blobUrl(`${API.di}/v1/analyses/${analysis.analysis_id}/pages/${page}`).then((x) => setUrl((u = x))).catch((e) => setErr(String(e.message)));
    return () => {
      if (u) URL.revokeObjectURL(u);
    };
  }, [analysis?.analysis_id, page, pages]);
  const fields: Record<string, any> = analysis?.extraction?.fields ?? {};
  const boxes = Object.entries(fields).filter(([, f]) => f.bbox && (f.page ?? 1) === page);
  const stamps = [...(analysis?.stamp?.detections ?? []), ...(analysis?.signature?.detections ?? []), ...(analysis?.qr?.codes ?? [])]
    .filter((d: any) => d.bbox && (d.page ?? 1) === page);
  return (
    <div className="split">
      <div>
        <div className="row between" style={{ marginBottom: 8 }}>
          <span className="muted small">Page {page} of {pages || "-"} · evidence boxes link to the field table</span>
          <div className="row">
            <button className="btn ghost small" disabled={page <= 1} onClick={() => setPage(page - 1)}>‹</button>
            <button className="btn ghost small" disabled={page >= pages} onClick={() => setPage(page + 1)}>›</button>
          </div>
        </div>
        {err ? <div className="err">{err}</div> : null}
        {url ? (
          <div className="docview">
            <img src={url} alt={`page ${page}`} />
            {boxes.map(([name, f]) => (
              <div key={name} className={`bbox ${sel === name ? "sel" : ""}`} title={`${name}: ${String(f.value)}`} onClick={() => setSel(name)}
                   style={{ left: `${f.bbox[0] * 100}%`, top: `${f.bbox[1] * 100}%`, width: `${(f.bbox[2] - f.bbox[0]) * 100}%`, height: `${(f.bbox[3] - f.bbox[1]) * 100}%` }} />
            ))}
            {stamps.map((d: any, i: number) => (
              <div key={`s${i}`} className="bbox stamp" title={d.type ?? d.color ?? d.ink ?? "detection"}
                   style={{ left: `${d.bbox[0] * 100}%`, top: `${d.bbox[1] * 100}%`, width: `${(d.bbox[2] - d.bbox[0]) * 100}%`, height: `${(d.bbox[3] - d.bbox[1]) * 100}%` }} />
            ))}
          </div>
        ) : pages ? <div className="empty">Loading page…</div> : <div className="empty">No page images stored for this file.</div>}
      </div>
      <div className="table-wrap">
        <table>
          <thead><tr><th>Field</th><th>Value</th><th>Confidence</th><th>Method</th></tr></thead>
          <tbody>
            {Object.entries(fields).map(([name, f]) => (
              <tr key={name} className={`fieldrow ${sel === name ? "sel" : ""}`} onClick={() => { setSel(name); if (f.page) setPage(f.page); }}>
                <td className="mono">{name}{f.mandatory ? <span className="muted"> *</span> : null}</td>
                <td style={{ maxWidth: 260, wordBreak: "break-word" }}>
                  {f.value === null || f.value === undefined ? <span className="muted">not found</span> : Array.isArray(f.value) ? f.value.join("; ") : String(f.value)}
                  {f.validation ? <div className="small muted">{f.validation}</div> : null}
                </td>
                <td><Conf v={f.value == null ? null : f.confidence} /></td>
                <td className="small muted">{f.method ?? "-"}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <div className="row" style={{ marginTop: 12 }}>
          <Badge value={analysis?.stamp?.present ? "PASS" : "NOT_APPLICABLE"} label={`stamp ${analysis?.stamp?.present ? "detected" : "not detected"}`} />
          <Badge value={analysis?.signature?.present ? "PASS" : "NOT_APPLICABLE"} label={`signature ${analysis?.signature?.present ? "detected" : "not detected"}`} />
          <Badge value={analysis?.qr?.decoded ? "PASS" : "NOT_APPLICABLE"} label={`QR ${analysis?.qr?.decoded ? "decoded" : "none"}`} />
          <Badge value={(analysis?.tamper?.score ?? 0) >= 0.8 ? "FAIL" : (analysis?.tamper?.score ?? 0) >= 0.5 ? "UNCERTAIN" : "PASS"}
                 label={`tamper ${analysis?.tamper?.score ?? "-"}`} />
        </div>
      </div>
    </div>
  );
}
