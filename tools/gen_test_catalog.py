#!/usr/bin/env python3
"""Render docs/test-cases.md from the BRD traceability matrix + test-data/manifest.json + the automated suites."""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

BRD_TC = [
    ("TC-001", "FR-002", "Document intake validation (format, size, malware, corrupt/protected)", "SRV02-05/07/08/09, ED01-07 · unit: test_sniff_formats, test_corrupt_and_encrypted_pdfs_detected, test_eicar_detected_without_clamav"),
    ("TC-002", "FR-003", "Bilingual OCR (Arabic + English, mixed script)", "SRV02-11 (Tesseract path) · unit: test_text_layer_extraction_with_boxes, test_language_detection"),
    ("TC-003", "FR-004", "OCR confidence; low confidence flagged (G11)", "SRV02-11, SRV02-12 · unit: test_low_confidence_evidence_is_uncertain"),
    ("TC-004", "FR-005", "Classification against the SDF library, threshold P01", "SRV02-07, ED01-09 · unit: test_classification_of_generated_documents"),
    ("TC-005", "FR-006", "Unrecognised / low-confidence classification -> REFER (G09)", "SRV02-07 · unit: test_wrong_type_and_low_confidence"),
    ("TC-006", "FR-007", "Field extraction with value, page and bounding box", "all document cases · unit: test_text_layer_extraction_with_boxes · e2e: test_document_intelligence_standalone"),
    ("TC-007", "FR-013", "Service rule validation (SDF Section 12)", "SRV02-02/03, ED01-02/03, SRV19-02/03, BP02-02, IBDAA-02/03/04, RTN-02, LICINQ-02, TAD1-02/03, IP01-03, BD01-02 · unit: test_dsl.py"),
    ("TC-008", "FR-014", "SDF versioning without code changes (effective date)", "e2e: test_sdf_new_version_takes_effect_without_redeploy"),
    ("TC-009", "FR-015", "All failed rules returned with result, confidence, evidence and error code", "e2e: test_every_failed_rule_is_returned_with_code_and_bilingual_message"),
    ("TC-010", "FR-020", "WhatsApp channel", "NOT IMPLEMENTED in this release (channel=whatsapp accepted by the API; chatbot middleware out of scope)"),
    ("TC-011", "FR-021", "Chatbot middleware", "NOT IMPLEMENTED in this release"),
    ("TC-012", "FR-022", "Single pipeline for all channels", "API accepts channel portal|app|whatsapp; same pipeline (manual check)"),
    ("TC-013", "FR-001/023", "Digital UAQ integration: authenticated push, request_id ack, decision & status pull", "ED01-01, ED01-10 · e2e: test_idempotent_resubmission_and_conflict, test_async_submission_and_status_polling, test_unknown_service_and_bad_hash_rejected_at_intake"),
    ("TC-014", "FR-024", "Permit system update on final approval", "outbound job -> integration-mock /v1/permit-system/updates (inspect /api/int/v1/updates)"),
    ("TC-015", "FR-025", "Licensing system update on final approval", "DED services -> /v1/licensing-system/updates"),
    ("TC-016", "FR-026", "Records archive (documents, extracted data, results)", "object store + attachments/analyses/rule_results tables · e2e: test_complete_traceability_for_an_application"),
    ("TC-017", "FR-027", "Webhooks with retry and idempotency, HMAC signature", "e2e: test_webhook_delivered_with_valid_signature"),
    ("TC-018", "FR-028", "OAuth2 secured APIs (+ mTLS at the gateway)", "e2e: test_oauth_client_credentials_and_scopes, test_pkce_authorization_code_flow · deploy/nginx/mtls.conf.example"),
    ("TC-019", "FR-029", "Encryption and RBAC", "e2e: test_rbac_reviewer_read_only, test_officer_confirm_override_and_scope · unit: test_signing_key_encrypted_at_rest"),
    ("TC-020", "FR-030", "On-premise hosting (local Qwen on 2x L40S, cloud blocked by policy)", "docker-compose.gpu.yml; ALLOW_CLOUD=false enforced by llm-gateway (manual)"),
    ("TC-021", "FR-031", "Decision audit log with model, SDF and rule versions", "e2e: test_complete_traceability_for_an_application, test_audit_chain_intact"),
    ("TC-022", "FR-017", "HITL: low confidence / REJECT / sensitive actions to the officer queue", "SRV02-02/10, ED01-03, IP01-02, BD01-02 · unit: test_modes, test_sensitive_and_no_ai_services_always_go_to_officer"),
    ("TC-023", "FR-032", "Response time (<= 2.5 s / document, <= 10 s / application)", "e2e: test_case[*] asserts processing_ms < 10 s; test_document_intelligence_standalone < 2.5 s"),
    ("TC-024", "FR-033", "Availability and scale (75 -> 150 concurrent users)", "Horizontal scaling via replicas + Postgres SKIP LOCKED queue; load test not run (see docs/test-plan.md)"),
    ("TC-025", "FR-034", "Accuracy monitoring with drift signals", "dashboard Compliance > Document types; DI feedback API · e2e: test_analytics_endpoints"),
    ("TC-026", "FR-008", "QR / barcode verification against the issuer (G13/G14) and Digital UAQ (G30)", "TAD1-04 · unit: test_qr_decoding_on_e_document"),
    ("TC-027", "FR-009", "Stamp and signature detection (G15/G16)", "ED01-08, SRV19-01 · unit: test_stamp_detection"),
    ("TC-028", "FR-010", "Forgery / tampering (G17/G18) and document reuse (G20)", "SRV02-06, SRV02-14 · unit: test_forensics_flags_edited_pdf_but_not_genuine, test_tamper_thresholds"),
    ("TC-029", "FR-011", "Validity and expiry (G21-G24)", "SRV02-04, ED01-05 · unit: test_expired_document_returns, test_max_age_for_non_expiring_documents"),
    ("TC-030", "FR-012", "Cross-document consistency with bilingual names (G25-G29)", "SRV02-03/10, ED01-06, TAD1-01 · unit: test_identity_consistency, test_names_match_across_scripts_and_romanisation"),
    ("TC-031", "FR-016", "Decision engine precedence, STP and AUTO_REJECT", "all APPROVE/REJECT cases · unit: test_precedence, test_modes"),
    ("TC-032", "FR-018", "Officer workbench: evidence highlights, confirm / override with mandatory reason", "e2e: test_officer_confirm_override_and_scope · dashboard Application > Documents"),
    ("TC-033", "FR-019", "Bilingual applicant messages with parameters", "SRV02-03/04, BP02-02, IBDAA-04 · unit: test_message_parameters_filled_bilingual"),
]


def main() -> None:
    m = json.loads((ROOT / "test-data" / "manifest.json").read_text())
    out = ["# Test cases", "",
           "Generated by `tools/gen_test_catalog.py`. Three layers:", "",
           "1. **BRD traceability (TC-001..TC-033)** - how each BRD test case is covered.",
           "2. **Data-driven application cases** - synthetic applications in `test-data/applications/*.json` with the expected engine outcome;",
           "   replayed by `tests/e2e/test_platform.py::test_case` and `tools/idpclient.py run-all`.",
           "3. **Unit tests** - `tests/unit` (DSL, matching, validators, decision logic, global rules, SDF seed, document engines, agent runtime, auth).", "",
           "Run everything: `tools/run_local.sh start && tools/run_e2e.sh`.", "",
           "## 1. BRD traceability", "", "| Test case | Requirement | Scenario | Coverage |", "|---|---|---|---|"]
    out += [f"| {a} | {b} | {c} | {d} |" for a, b, c, d in BRD_TC]
    out += ["", f"## 2. Application cases ({len(m['cases'])})", "",
            f"Submission date for every case: `{m['submission_date']}` (validity rules are evaluated against it). People and companies are fictitious.", "",
            "| Case | Service | Scenario | Expected decision | Mode | Rules expected to fail | Rules expected to pass | BRD tags |", "|---|---|---|---|---|---|---|---|"]
    for c in m["cases"]:
        e = c["expect"]
        out.append(f"| {c['case_id']} | {c['service_id']} | {c['title']}{(' - ' + c['notes']) if c.get('notes') else ''} | {e.get('decision', 'ANY')} | "
                   f"{e.get('decision_mode', '-')} | {', '.join(e.get('fail', []) + e.get('uncertain', [])) or '-'} | {', '.join(e.get('pass', [])) or '-'} | "
                   f"{', '.join(c['tags'])} |")
    unit = []
    for f in sorted((ROOT / "tests").rglob("test_*.py")):
        names = re.findall(r"^(?:async )?def (test_\w+)", f.read_text(), re.M)
        unit.append(f"- `{f.relative_to(ROOT)}`: {len(names)} tests - " + ", ".join(f"`{n}`" for n in names))
    out += ["", "## 3. Automated test modules", ""] + unit + [""]
    (ROOT / "docs" / "test-cases.md").write_text("\n".join(out), encoding="utf-8")
    print("docs/test-cases.md written")


if __name__ == "__main__":
    main()
