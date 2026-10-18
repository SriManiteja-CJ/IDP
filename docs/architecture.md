# Architecture

## 1. Services

| Service | Responsibility | Schema | Key endpoints |
|---|---|---|---|
| **auth-service** | OAuth 2.0 authorization server; local and LDAP identities; clients, users, roles, approver service scopes; RS256 signing keys (encrypted at rest, rotatable); login log | `auth` | `/.well-known/openid-configuration`, `/.well-known/jwks.json`, `/oauth2/authorize`, `/oauth2/token`, `/oauth2/introspect`, `/oauth2/revoke`, `/oauth2/userinfo`, `/v1/users`, `/v1/clients`, `/v1/settings/ldap` |
| **sdf-registry** | Versioned Service Definition File: releases, entities (service, doc_type, parameter, list, global_rule, error_code), validation, effective-date resolution, rule-compiler agent | `sdf` | `/v1/releases[/{v}/{kind}/{key}]`, `/v1/releases/{v}/status`, `/v1/releases/{v}/diff`, `/v1/releases/{v}/export`, `/v1/resolve`, `/v1/dsl/validate`, `/v1/rule-compiler`, `/v1/stats` |
| **document-intelligence** | Per-document agent graph; RAG library index; page images; feedback for accuracy monitoring | `docintel` | `/v1/analyze`, `/v1/analyze/upload`, `/v1/analyses[/{id}[/pages/{n}]]`, `/v1/analyses/{id}/feedback`, `/v1/pipeline`, `/v1/stats`, `/v1/library/refresh` |
| **adjudication** | Application intake (idempotent, claim-check), per-application agent graph, global rules, decision engine, HITL queue, evidence ledger, webhooks, permit/licensing pushes, analytics, traces, audit | `adjudication` (+ `telemetry`) | `/v1/applications`, `/v1/applications/{ref}/decision`, `/v1/applications/{ref}/status`, `/v1/officer/queue`, `/v1/applications/{id}/officer-decision`, `/v1/applications/{id}/trace`, `/v1/applications/{id}/ledger`, `/v1/analytics/*`, `/v1/audit` |
| **llm-gateway** | OpenAI-compatible facade over local vLLM (Qwen2.5-VL), cloud OpenAI-compatible, Claude (Anthropic SDK) and mock; data-residency policy; usage accounting; provider switching | `llm` | `/v1/chat/completions`, `/v1/embeddings`, `/v1/providers`, `/v1/providers/active`, `/v1/usage` |
| **integration-mock** | UAQ registers (INT-03), Digital UAQ document/data verification (G30), issuer QR verification (G13), permit / licensing receivers (INT-04), webhook sink | - | `/v1/registers/{name}/{key}`, `/v1/digital-uaq/verify`, `/v1/issuers/verify`, `/v1/permit-system/updates`, `/v1/licensing-system/updates`, `/v1/webhooks/*` |
| **gateway** | nginx: dashboard SPA, `/api/*` routing, rate limiting, security headers, TLS / mTLS | - | `/api/{auth,sdf,di,adj,llm,int}/...` |

The services share one PostgreSQL cluster. Each service owns its schema and migrations (database-per-service). The only shared
schema is `telemetry` (spans and the audit trail), which works like a collector sink and can be swapped for an
OpenTelemetry backend.

## 2. Processing flow (BRD 10.7)

```mermaid
sequenceDiagram
  participant D as Digital UAQ
  participant A as adjudication
  participant S as sdf-registry
  participant I as document-intelligence
  participant L as llm-gateway
  participant R as registers / Digital UAQ verify
  D->>A: POST /v1/applications (OAuth2 + mTLS)
  A->>A: idempotency (request_id + payload hash), claim-check store, ledger "received"
  A->>S: resolve(service, submission_date) -> SDF bundle
  par per attachment
    A->>I: analyze(storage_uri, expected type, fields, params)
    I->>L: VLM classify / extract (images + OCR text)
    I->>R: issuer QR / Digital UAQ verification
  end
  A->>A: completeness, re-mapping, G01-G31, consistency, fines (G31)
  A->>R: register lookups (DSL register())
  A->>L: rule-judge for plain-language rules
  A->>A: decision (precedence, STP, AUTO_REJECT), messages, ledger, officer task
  A-->>D: 200 decision / 202 + webhook events
```

### Adjudication agent graph

`load_sdf → {validate_application, analyze_documents, fines} → completeness → {document_checks, consistency, service_rules} → decide → route_hitl`

### Document intelligence agent graph

`intake(C0) → preprocess → {ocr → classify(C2) → extract(C3), qr, stamp_signature, forensics} → verify(C4) → assemble`

Agents are registered classes (`idp_common.agents.Agent`). The `AgentGraph` executes the DAG with dependency waits,
concurrent branches, optional nodes, timeouts and failure isolation. Every node execution is an `agent` span with its
summary and metrics, and every tool, register, LLM and rule call is a child span. `describe()` returns the graph, so the
dashboard can draw the flow and colour it with the spans of a real run.

## 3. Decision logic (BRD 10.8)

- A rule returns PASS, FAIL, UNCERTAIN or NOT_APPLICABLE. A FAIL takes the rule's `on_fail` outcome, and an UNCERTAIN always maps to REFER.
- Precedence is REJECT > REFER > RETURN > APPROVE. APPROVE requires that every applicable rule passes.
- **Confidence:** every value carries the minimum confidence of its evidence. A result below P02 is UNCERTAIN, so nothing is approved, or failed, on weak evidence.
- **Mode:** `auto` for STP APPROVE (`stp_eligible = Yes`), for RETURN, and for REJECT only when `auto_reject_enabled`. Everything
  else is `recommended` and creates an officer task. Services with AI level None and sensitive actions (refunds, cancellations) always go to an officer.
- A rule that depends on a missing document or a missing mandatory application field is NOT_APPLICABLE; the completeness
  rule (G05/G06/G32) reports it instead, so the applicant gets RETURN and not REFER.

## 4. Security

- OAuth 2.0 everywhere. Services validate RS256 JWTs against the JWKS (cached) and check scopes for service tokens and roles for user tokens.
  Approvers can only act on the services in their `services` claim (`*` and prefix wildcards allowed).
- The gateway terminates TLS 1.2/1.3. mTLS is required for the Digital UAQ integration routes (`deploy/nginx/mtls.conf.example`).
- **Secrets:** client secrets and passwords are scrypt-hashed, signing keys are AES-256-GCM encrypted at rest, and attachments are optionally AES-256-GCM encrypted in object storage.
- **PDPL:** Emirates ID numbers are masked in trace payloads, and data stays on-premise (cloud LLM providers are blocked unless `ALLOW_CLOUD=true`).
- **Tamper evidence:** the evidence ledger (per application) and the audit trail (platform) are SHA-256 hash chains with verification endpoints.

## 5. Scalability and availability

- Stateless services scale horizontally (`deploy.replicas`). The application queue is a Postgres `FOR UPDATE SKIP LOCKED` job queue with
  retries and exponential backoff, and jobs stuck after a crash are recovered.
- Document analysis concurrency is bounded per replica (`ANALYSIS_CONCURRENCY`). PDFium is serialised in-process, so scale out with replicas.
- Graceful degradation: an unavailable register, verification service or LLM makes the affected rules UNCERTAIN (REFER), never a silent approval (BRD R-06).

## 6. Extensibility

| To add | How |
|---|---|
| a service / attachment / rule / parameter / list / error code | SDF data in a draft release; no code |
| a document type | SDF `doc_type` entity (fields, issuers, QR/stamp/sign flags, verify method, aliases), then `POST /v1/library/refresh` re-indexes the RAG library |
| a check function for rules | `@fn("name", doc)` in `idp_common/dsl/functions.py` |
| an agent | subclass `Agent`, add a `Node` to the graph in `pipeline.py` / `agents.py` |
| an LLM provider | subclass `Provider` in `llm-gateway/app/providers.py` |
| a register / external system | implement the integration HTTP contract (`/v1/registers/{name}/{key}`, `/v1/digital-uaq/verify`) |
