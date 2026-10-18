import { Background, Controls, Edge, Handle, MarkerType, Node, Position, ReactFlow } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { useMemo, useState } from "react";
import { Badge, Json, ms } from "./ui";

export interface Span {
  span_id: string;
  trace_id: string;
  parent_id: string | null;
  service: string;
  name: string;
  kind: string;
  status: string;
  application_id?: string;
  document_id?: string | null;
  started_at: string;
  duration_ms: number;
  attributes: any;
  input: any;
  output: any;
  events: any[];
  error?: string | null;
}

export interface GraphDef {
  graph: string;
  title: string;
  nodes: { id: string; label: string; agent: string; description: string; check_class?: string | null; layer: number; optional: boolean }[];
  edges: { from: string; to: string }[];
}

function AgentNode({ data }: { data: any }) {
  return (
    <div className={`agent-node st-${data.status ?? "pending"} ${data.selected ? "sel" : ""}`} title={data.description}>
      <Handle type="target" position={Position.Top} style={{ opacity: 0 }} />
      <div className="row between" style={{ gap: 6 }}>
        <span className="t">{data.label}</span>
        {data.check_class ? <span className="chip">{data.check_class}</span> : null}
      </div>
      <div className="m">{data.summary || data.agent}</div>
      <div className="row between m" style={{ marginTop: 4 }}>
        <span>{data.status ?? "not run"}</span>
        <span className="tnum">{data.duration != null ? ms(data.duration) : ""}{data.children ? ` · ${data.children} calls` : ""}</span>
      </div>
      <Handle type="source" position={Position.Bottom} style={{ opacity: 0 }} />
    </div>
  );
}

const nodeTypes = { agent: AgentNode };

/** Visual agent flow: the pipeline DAG coloured by what actually happened in this run (spans). */
export default function AgentFlow({ graph, spans, scopeDoc }: { graph: GraphDef; spans: Span[]; scopeDoc?: string | null }) {
  const [sel, setSel] = useState<string | null>(null);
  const relevant = useMemo(
    () => spans.filter((s) => s.kind === "agent" && s.attributes?.graph === graph.graph && (!scopeDoc || s.document_id === scopeDoc)),
    [spans, graph.graph, scopeDoc],
  );
  const byNode = useMemo(() => {
    const m: Record<string, Span> = {};
    for (const s of relevant) {
      const id = s.attributes?.node_id;
      if (id) m[id] = s;
    }
    return m;
  }, [relevant]);
  const childrenOf = (spanId: string) => spans.filter((s) => s.parent_id === spanId);
  const layers: Record<number, string[]> = {};
  graph.nodes.forEach((n) => (layers[n.layer] = [...(layers[n.layer] ?? []), n.id]));
  const nodes: Node[] = graph.nodes.map((n) => {
    const s = byNode[n.id];
    const idx = layers[n.layer].indexOf(n.id);
    const count = layers[n.layer].length;
    const status = s ? (s.status === "ok" && s.attributes?.result_status ? s.attributes.result_status : s.status) : undefined;
    return {
      id: n.id, type: "agent",
      position: { x: (idx - (count - 1) / 2) * 236, y: n.layer * 150 },
      data: {
        label: n.label, agent: n.agent, description: n.description, check_class: n.check_class, status,
        duration: s?.duration_ms, summary: s?.output?.summary, children: s ? childrenOf(s.span_id).length : 0, selected: sel === n.id,
      },
    };
  });
  const edges: Edge[] = graph.edges.map((e) => ({
    id: `${e.from}-${e.to}`, source: e.from, target: e.to, animated: !byNode[e.to],
    markerEnd: { type: MarkerType.ArrowClosed, width: 16, height: 16 }, style: { strokeWidth: 1.5 },
  }));
  const selSpan = sel ? byNode[sel] : null;
  const selDef = graph.nodes.find((n) => n.id === sel);
  return (
    <div className="stack" style={{ gap: 14 }}>
      <div className="flow">
        <ReactFlow nodes={nodes} edges={edges} nodeTypes={nodeTypes} fitView minZoom={0.3} onNodeClick={(_, n) => setSel(n.id)}
                   proOptions={{ hideAttribution: true }} nodesDraggable={false}>
          <Background gap={20} size={1} />
          <Controls showInteractive={false} />
        </ReactFlow>
      </div>
      <div className="card" style={{ boxShadow: "none", border: "1px solid var(--line)", maxHeight: 520, overflowY: "auto" }}>
        {!selDef ? (
          <div className="muted">Select an agent to see its inputs, outputs, tool and model calls.
            <div className="legend" style={{ marginTop: 14 }}>
              <span><i style={{ background: "var(--good)" }} />ok</span><span><i style={{ background: "var(--warning)" }} />warning (issues found)</span>
              <span><i style={{ background: "var(--critical)" }} />error</span><span><i style={{ background: "var(--line)" }} />skipped / not run</span>
            </div>
          </div>
        ) : (
          <div className="stack">
            <div className="row between">
              <h3 style={{ margin: 0 }}>{selDef.label}</h3>
              <Badge value={selSpan ? (selSpan.attributes?.result_status ?? selSpan.status) : "skipped"} />
            </div>
            <div className="muted small">{selDef.description}</div>
            <div className="kv">
              <div>Agent</div><div className="mono">{selDef.agent}</div>
              <div>Check class</div><div>{selDef.check_class ?? "-"}</div>
              <div>Duration</div><div>{ms(selSpan?.duration_ms)}</div>
              <div>Span</div><div className="mono small">{selSpan?.span_id ?? "-"}</div>
            </div>
            {selSpan?.error ? <div className="err">{selSpan.error}</div> : null}
            {selSpan?.output ? (<><b className="small">Output</b><Json value={selSpan.output} /></>) : null}
            {selSpan ? (
              <>
                <b className="small">Tool / model calls ({childrenOf(selSpan.span_id).length})</b>
                {childrenOf(selSpan.span_id).map((c) => (
                  <details key={c.span_id} className="card" style={{ padding: 10, boxShadow: "none", border: "1px solid var(--line-2)" }}>
                    <summary className="row between" style={{ cursor: "pointer" }}>
                      <span><span className="chip">{c.kind}</span> <span className="mono">{c.name}</span></span>
                      <span className="small tnum">{ms(c.duration_ms)} <Badge value={c.status} /></span>
                    </summary>
                    {c.attributes ? <Json value={c.attributes} /> : null}
                    {c.input ? (<><div className="small muted">input</div><Json value={c.input} /></>) : null}
                    {c.output ? (<><div className="small muted">output</div><Json value={c.output} /></>) : null}
                  </details>
                ))}
              </>
            ) : null}
          </div>
        )}
      </div>
    </div>
  );
}

/** Span waterfall (Gantt) for complete traceability of a run across services. */
export function TraceTimeline({ spans }: { spans: Span[] }) {
  const [open, setOpen] = useState<Span | null>(null);
  if (!spans.length) return <div className="empty">No spans recorded.</div>;
  const t0 = Math.min(...spans.map((s) => new Date(s.started_at).getTime()));
  const t1 = Math.max(...spans.map((s) => new Date(s.started_at).getTime() + (s.duration_ms || 0)));
  const total = Math.max(t1 - t0, 1);
  const depth: Record<string, number> = {};
  const byId: Record<string, Span> = Object.fromEntries(spans.map((s) => [s.span_id, s]));
  const d = (s: Span): number => {
    if (depth[s.span_id] !== undefined) return depth[s.span_id];
    const p = s.parent_id ? byId[s.parent_id] : undefined;
    return (depth[s.span_id] = p ? d(p) + 1 : 0);
  };
  const sorted = [...spans].sort((a, b) => +new Date(a.started_at) - +new Date(b.started_at));
  return (
    <div className="split">
      <div>
        <div className="legend" style={{ marginBottom: 10 }}>
          {[["graph", "pipeline"], ["agent", "agent"], ["tool", "tool / HTTP"], ["llm", "LLM call"], ["rule", "rule"], ["llm-provider", "model provider"]].map(([k, l]) => (
            <span key={k}><i className={`k-${k}`} />{l}</span>
          ))}
        </div>
        <div className="gantt" role="list">
          {sorted.slice(0, 600).map((s) => {
            const left = ((new Date(s.started_at).getTime() - t0) / total) * 100;
            const width = Math.max(((s.duration_ms || 0) / total) * 100, 0.3);
            return (
              <div key={s.span_id} className="g-row" role="listitem" onClick={() => setOpen(s)} title={`${s.service} · ${s.name}`}>
                <span style={{ paddingInlineStart: d(s) * 12, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                  <span className="muted">{s.service.replace("document-intelligence", "docintel")} </span>{s.name}
                </span>
                <div className="g-bar-wrap">
                  <div className={`g-bar k-${s.kind} ${s.status === "error" ? "g-err" : ""}`} style={{ insetInlineStart: `${left}%`, width: `${width}%` }} />
                </div>
                <span className="tnum small" style={{ textAlign: "end" }}>{ms(s.duration_ms)}</span>
              </div>
            );
          })}
        </div>
      </div>
      <div className="card" style={{ boxShadow: "none", border: "1px solid var(--line)", maxHeight: 640, overflowY: "auto" }}>
        {open ? (
          <div className="stack">
            <div className="row between"><b className="mono">{open.name}</b><Badge value={open.status} /></div>
            <div className="kv">
              <div>Service</div><div>{open.service}</div><div>Kind</div><div>{open.kind}</div>
              <div>Started</div><div className="small">{new Date(open.started_at).toISOString()}</div>
              <div>Duration</div><div>{ms(open.duration_ms)}</div>
              <div>Trace / span</div><div className="mono small">{open.trace_id.slice(0, 12)}… / {open.span_id}</div>
            </div>
            {open.error ? <div className="err">{open.error}</div> : null}
            <b className="small">Attributes</b><Json value={open.attributes} />
            {open.input ? (<><b className="small">Input</b><Json value={open.input} /></>) : null}
            {open.output ? (<><b className="small">Output</b><Json value={open.output} /></>) : null}
          </div>
        ) : <div className="muted">Select a span to inspect its attributes, input and output.</div>}
      </div>
    </div>
  );
}
