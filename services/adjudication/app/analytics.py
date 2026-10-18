"""Dashboard analytics (BRD 7.3: RPT-001 daily operations, RPT-002 system performance,
RPT-003 decision & reason-code analytics; FR-034 accuracy monitoring)."""
from __future__ import annotations

import datetime as dt
import functools
import inspect


def _window(days: int) -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)


async def overview(rt, days: int = 30, department: str | None = None, service_id: str | None = None):
    p = {"f": _window(days), "d": department, "s": service_id}
    f = "created_at >= :f AND (CAST(:d AS text) IS NULL OR department=:d) AND (CAST(:s AS text) IS NULL OR service_id=:s)"
    totals = await rt.db.fetch_one(f"""
        SELECT count(*) AS applications,
               sum(CASE WHEN decision='APPROVE' THEN 1 ELSE 0 END) AS approve,
               sum(CASE WHEN decision='RETURN' THEN 1 ELSE 0 END) AS return,
               sum(CASE WHEN decision='REJECT' THEN 1 ELSE 0 END) AS reject,
               sum(CASE WHEN decision='REFER' THEN 1 ELSE 0 END) AS refer,
               sum(CASE WHEN decision_mode='auto' THEN 1 ELSE 0 END) AS auto,
               sum(CASE WHEN decision_mode='auto' AND decision='APPROVE' THEN 1 ELSE 0 END) AS stp_approved,
               sum(CASE WHEN status='officer_review' THEN 1 ELSE 0 END) AS pending_officer,
               sum(CASE WHEN status='failed' THEN 1 ELSE 0 END) AS failed,
               sum(CASE WHEN status IN ('received','processing') THEN 1 ELSE 0 END) AS in_progress,
               avg(processing_ms) AS avg_processing_ms,
               percentile_cont(0.95) WITHIN GROUP (ORDER BY processing_ms) AS p95_processing_ms,
               avg(confidence) AS avg_confidence
        FROM applications WHERE {f}""", p)
    docs = await rt.db.fetch_one(f"""
        SELECT count(*) AS documents, avg(t.classification_confidence) AS avg_classification_confidence,
               avg((t.analysis->>'processing_ms')::float) AS avg_document_ms
        FROM attachments t JOIN applications a ON a.id=t.application_id
        WHERE a.created_at >= :f AND (CAST(:d AS text) IS NULL OR a.department=:d) AND (CAST(:s AS text) IS NULL OR a.service_id=:s)""", p)
    overrides = await rt.db.fetch_one(f"""
        SELECT sum(CASE WHEN o.action='override' THEN 1 ELSE 0 END) AS overrides,
               sum(CASE WHEN o.action IN ('confirm','override','request_info') THEN 1 ELSE 0 END) AS officer_decisions
        FROM officer_actions o JOIN applications a ON a.id=o.application_id WHERE o.created_at >= :f
          AND (CAST(:d AS text) IS NULL OR a.department=:d) AND (CAST(:s AS text) IS NULL OR a.service_id=:s)""", p)
    n = totals["applications"] or 0
    od = overrides["officer_decisions"] or 0
    return {
        "window_days": days, **totals, **docs,
        "stp_rate": round((totals["stp_approved"] or 0) / n, 4) if n else None,
        "automation_rate": round((totals["auto"] or 0) / n, 4) if n else None,
        "override_rate": round((overrides["overrides"] or 0) / od, 4) if od else None,
        "officer_decisions": od, "overrides": overrides["overrides"] or 0,
    }


async def timeseries(rt, days: int = 30, department: str | None = None):
    return await rt.db.fetch_all("""
        SELECT date_trunc('day', created_at) AS day, count(*) AS applications,
               sum(CASE WHEN decision='APPROVE' THEN 1 ELSE 0 END) AS approve, sum(CASE WHEN decision='RETURN' THEN 1 ELSE 0 END) AS return,
               sum(CASE WHEN decision='REJECT' THEN 1 ELSE 0 END) AS reject, sum(CASE WHEN decision='REFER' THEN 1 ELSE 0 END) AS refer,
               sum(CASE WHEN decision_mode='auto' THEN 1 ELSE 0 END) AS auto, avg(processing_ms) AS avg_ms
        FROM applications WHERE created_at >= :f AND (CAST(:d AS text) IS NULL OR department=:d) GROUP BY 1 ORDER BY 1""",
        {"f": _window(days), "d": department})


async def services(rt, days: int = 30, department: str | None = None):
    return await rt.db.fetch_all("""
        SELECT service_id, max(service_name) AS service_name, max(department) AS department, max(ai_level) AS ai_level,
               count(*) AS applications,
               sum(CASE WHEN decision='APPROVE' THEN 1 ELSE 0 END) AS approve, sum(CASE WHEN decision='RETURN' THEN 1 ELSE 0 END) AS return,
               sum(CASE WHEN decision='REJECT' THEN 1 ELSE 0 END) AS reject, sum(CASE WHEN decision='REFER' THEN 1 ELSE 0 END) AS refer,
               sum(CASE WHEN decision_mode='auto' THEN 1 ELSE 0 END) AS auto,
               sum(CASE WHEN final_decision IS NOT NULL AND final_decision <> decision THEN 1 ELSE 0 END) AS overridden,
               avg(processing_ms) AS avg_ms, avg(confidence) AS avg_confidence
        FROM applications WHERE created_at >= :f AND (CAST(:d AS text) IS NULL OR department=:d)
        GROUP BY service_id ORDER BY applications DESC""", {"f": _window(days), "d": department})


async def compliance(rt, days: int = 30, service_id: str | None = None):
    """Pass rate per check class C0-C7 and per global / service rule (latest run per application)."""
    p = {"f": _window(days), "s": service_id}
    base = """FROM rule_results r JOIN applications a ON a.id=r.application_id
              WHERE a.created_at >= :f AND (CAST(:s AS text) IS NULL OR a.service_id=:s)
                AND r.run_no = (SELECT max(run_no) FROM rule_results x WHERE x.application_id=r.application_id)"""
    by_class = await rt.db.fetch_all(f"""
        SELECT r.class, count(*) FILTER (WHERE r.status<>'NOT_APPLICABLE') AS evaluated,
               count(*) FILTER (WHERE r.status='PASS') AS pass, count(*) FILTER (WHERE r.status='FAIL') AS fail,
               count(*) FILTER (WHERE r.status='UNCERTAIN') AS uncertain, avg(r.confidence) FILTER (WHERE r.status IN ('PASS','FAIL')) AS avg_conf
        {base} GROUP BY r.class ORDER BY r.class""", p)
    by_rule = await rt.db.fetch_all(f"""
        SELECT r.rule_id, r.scope, max(r.class) AS class, max(r.error_code) AS error_code, max(r.evaluation) AS evaluation,
               count(*) FILTER (WHERE r.status<>'NOT_APPLICABLE') AS evaluated, count(*) FILTER (WHERE r.status='PASS') AS pass,
               count(*) FILTER (WHERE r.status='FAIL') AS fail, count(*) FILTER (WHERE r.status='UNCERTAIN') AS uncertain
        {base} GROUP BY r.rule_id, r.scope ORDER BY (count(*) FILTER (WHERE r.status IN ('FAIL','UNCERTAIN'))) DESC, r.rule_id LIMIT 80""", p)
    for row in by_class + by_rule:
        ev = row["evaluated"] or 0
        row["pass_rate"] = round((row["pass"] or 0) / ev, 4) if ev else None
    return {"by_class": by_class, "by_rule": by_rule}


async def reason_codes(rt, days: int = 30, department: str | None = None):
    return await rt.db.fetch_all("""
        SELECT r.error_code, r.effective_outcome AS outcome, count(*) AS occurrences, count(DISTINCT r.application_id) AS applications,
               array_agg(DISTINCT a.service_id) AS services
        FROM rule_results r JOIN applications a ON a.id=r.application_id
        WHERE r.status IN ('FAIL','UNCERTAIN') AND r.error_code IS NOT NULL AND a.created_at >= :f
          AND (CAST(:d AS text) IS NULL OR a.department=:d)
          AND r.run_no = (SELECT max(run_no) FROM rule_results x WHERE x.application_id=r.application_id)
        GROUP BY r.error_code, r.effective_outcome ORDER BY occurrences DESC LIMIT 40""", {"f": _window(days), "d": department})


async def agents(rt, days: int = 7):
    rows = await rt.db.fetch_all("""
        SELECT service, name, kind, count(*) AS runs, avg(duration_ms) AS avg_ms,
               percentile_cont(0.95) WITHIN GROUP (ORDER BY duration_ms) AS p95_ms,
               sum(CASE WHEN status='error' THEN 1 ELSE 0 END) AS errors, sum(CASE WHEN status='warning' THEN 1 ELSE 0 END) AS warnings,
               sum(CASE WHEN status='skipped' THEN 1 ELSE 0 END) AS skipped
        FROM telemetry.spans WHERE started_at >= :f AND kind IN ('agent','graph','llm','tool','rule','llm-provider')
        GROUP BY service, name, kind ORDER BY kind, runs DESC LIMIT 300""", {"f": _window(days)})
    for r in rows:
        r["error_rate"] = round((r["errors"] or 0) / r["runs"], 4) if r["runs"] else None
    return rows


async def officer_stats(rt):
    queues = await rt.db.fetch_all("""
        SELECT queue, priority, count(*) AS open, min(created_at) AS oldest, sum(CASE WHEN due_at < now() THEN 1 ELSE 0 END) AS overdue
        FROM officer_tasks WHERE status IN ('open','assigned') GROUP BY queue, priority ORDER BY queue, priority""")
    throughput = await rt.db.fetch_all("""
        SELECT actor, count(*) FILTER (WHERE action='confirm') AS confirmed, count(*) FILTER (WHERE action='override') AS overridden,
               count(*) FILTER (WHERE action='request_info') AS requested_info
        FROM officer_actions WHERE created_at >= now() - interval '30 days' GROUP BY actor ORDER BY 2 DESC""")
    avg_handle = await rt.db.fetch_val("SELECT avg(extract(epoch FROM completed_at - created_at)) FROM officer_tasks WHERE completed_at IS NOT NULL")
    return {"queues": queues, "officers": throughput, "avg_handling_seconds": avg_handle}


async def documents(rt, days: int = 30):
    return await rt.db.fetch_all("""
        SELECT t.doc_type_id, count(*) AS documents, avg(t.classification_confidence) AS avg_classification_confidence,
               sum(CASE WHEN t.effective_role <> t.slot_role THEN 1 ELSE 0 END) AS remapped,
               avg((t.analysis->'tamper'->>'score')::float) AS avg_tamper_score,
               avg((t.analysis->>'processing_ms')::float) AS avg_ms
        FROM attachments t JOIN applications a ON a.id=t.application_id
        WHERE a.created_at >= :f AND t.doc_type_id IS NOT NULL GROUP BY t.doc_type_id ORDER BY documents DESC LIMIT 60""",
        {"f": _window(days)})


async def llm_usage(rt, days: int = 7):
    return await rt.db.fetch_all("""
        SELECT name, coalesce(attributes->>'provider', '-') AS provider, coalesce(attributes->>'model','-') AS model, count(*) AS calls,
               avg(duration_ms) AS avg_ms, sum(coalesce((attributes->>'prompt_tokens')::int,0)) AS prompt_tokens,
               sum(coalesce((attributes->>'completion_tokens')::int,0)) AS completion_tokens,
               sum(CASE WHEN status='error' THEN 1 ELSE 0 END) AS errors
        FROM telemetry.spans WHERE kind='llm' AND started_at >= :f GROUP BY 1,2,3 ORDER BY calls DESC""", {"f": _window(days)})


ROUTES = [
    ("/analytics/overview", overview), ("/analytics/timeseries", timeseries), ("/analytics/services", services),
    ("/analytics/compliance", compliance), ("/analytics/reason-codes", reason_codes), ("/analytics/agents", agents),
    ("/analytics/officers", officer_stats), ("/analytics/documents", documents), ("/analytics/llm", llm_usage),
]


def bind(fn, rt):
    sig = inspect.signature(fn)
    params = [p for name, p in sig.parameters.items() if name != "rt"]

    @functools.wraps(fn)
    async def endpoint(**kw):
        return await fn(rt, **kw)

    endpoint.__signature__ = sig.replace(parameters=params)
    return endpoint
