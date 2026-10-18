# UAQ Intelligent Document Processing (IDP) - Digital Umm Al Quwain

An agentic, micro-service platform that **adjudicates service applications** (metadata + attachments) and
**validates and extracts documents**. It implements the BRD *IDP for Digital Umm Al Quwain v0.4*: 103 services
(52 Municipality, 24 Tourism, 27 Economy), 115 document types, 515 attachment slots, 628 service rules,
global rules G01-G31 and the bilingual error catalogue. Every service is **data in the Service Definition File
(SDF)**, not code.

| | |
|---|---|
| **Service 1 - Adjudication** | Digital UAQ pushes an application; agents check completeness, documents, consistency and service rules, then decide APPROVE / RETURN / REJECT / REFER with evidence, bilingual messages and officer routing. |
| **Service 2 - Document intelligence** | Per document: intake and malware scan, rendering, Arabic/English OCR, classification (lexical + pgvector RAG + vision LLM), field extraction with bounding boxes, QR, stamp and signature detection, forensics, issuer and Digital UAQ verification. Usable on its own. |
| **AI** | Qwen2.5-VL on 2× NVIDIA L40S through vLLM (on-premise). Optional cloud providers for testing: OpenAI-compatible (e.g. Qwen on DashScope) or Claude. A deterministic offline mock is also available. |
| **Auth** | OAuth 2.0 authorization server: client credentials (Digital UAQ, internal services), authorization code + PKCE (dashboard), refresh tokens, JWKS. Sign-in with local accounts or enterprise LDAP / AD (optional). |
| **Traceability** | Each agent, tool, rule, HTTP and model call is a span (W3C traceparent across services). Each application has a hash-chained evidence ledger, and there is a platform-wide hash-chained audit trail. |
| **Dashboard** | Operations KPIs, compliance by check class, reason codes, the officer workbench, application detail with document evidence highlights, a **visual agent flow** per application and per document, span timelines, the SDF catalogue and editor, the rule-compiler agent, administration. Arabic and English, light and dark themes. |
| **Data** | PostgreSQL (one schema per service) + pgvector for RAG; MinIO / S3 claim-check storage (AES-256-GCM optional). |

## Architecture

```mermaid
flowchart LR
  subgraph DUAQ[Digital Umm Al Quwain]
    P[Portal / App / WhatsApp]
  end
  P -- OAuth2 client credentials + mTLS --> GW[API gateway<br/>nginx + dashboard]
  GW --> ADJ[adjudication<br/>agent graph + HITL + ledger]
  GW --> DI[document-intelligence<br/>agent graph per document]
  GW --> SDF[sdf-registry<br/>versioned service definitions]
  GW --> AUTH[auth-service<br/>OAuth2 / JWKS / LDAP]
  ADJ -- analyze --> DI
  ADJ -- resolve SDF --> SDF
  ADJ -- registers INT-03 --> INT[integration adapter<br/>registers, Digital UAQ verify, permit/licensing]
  DI -- verify QR / e-documents --> INT
  ADJ & DI & SDF -- chat / embeddings --> LLM[llm-gateway]
  LLM --> VLLM[vLLM: Qwen2.5-VL<br/>2x NVIDIA L40S]
  LLM -. testing only .-> CLOUD[Cloud: OpenAI-compatible / Claude]
  ADJ & DI & SDF & AUTH & LLM --> PG[(PostgreSQL + pgvector)]
  ADJ & DI --> S3[(MinIO / S3)]
  DI --> AV[ClamAV]
  ADJ -- webhooks HMAC --> P
```

Details: [docs/architecture.md](docs/architecture.md) · SDF and rule language: [docs/sdf-authoring.md](docs/sdf-authoring.md) ·
Deployment and GPU sizing: [docs/deployment.md](docs/deployment.md) · Test cases: [docs/test-cases.md](docs/test-cases.md)

## Repository layout

```
libs/idp-common/        shared platform library: config, DB + migrations, OAuth2 resource server, tracing, agent runtime,
                        rule DSL (parser / evaluator / functions), bilingual name matching, validators, job queue, storage, audit
services/
  auth-service/         OAuth 2.0 server (client credentials, auth code + PKCE, refresh, password for CLI), local + LDAP sign-in
  sdf-registry/         SDF releases (draft -> submitted -> approved -> retired), entities, validation, resolve, rule-compiler agent
  document-intelligence/ document agents + engines (files, pages/OCR, classify, extract, vision, forensics)
  adjudication/         application intake, agent pipeline, global rules G01-G33, decision engine, HITL, ledger, webhooks, analytics
  llm-gateway/          OpenAI-compatible facade: local vLLM / cloud / Claude / mock, policy, usage
  integration-mock/     UAQ registers (INT-03), Digital UAQ verification (G30), issuer QR, permit/licensing receivers, webhook sink
frontend/               React + TypeScript dashboard (Vite), Figma DED theme
sdf/seed/               SDF generated from the BRD (tools/brd_to_sdf.py)
sdf/expressions/        curated rule expressions, aliases, platform rules (YAML - merged on first start)
test-data/              synthetic documents, register fixtures, 50 application test cases (tools/generate_test_data.py)
tests/                  unit (78) and end-to-end (64) tests
deploy/                 Dockerfiles, nginx gateway (+ mTLS), Postgres init, LDAP test directory, dev PKI
```

## Quick start (Docker)

```bash
cp .env.example .env
```

```bash
docker compose up -d --build
```

Open http://localhost:8080 and sign in as `admin` with `ADMIN_PASSWORD` (`Admin@12345` by default). Demo users
(password `DEMO_PASSWORD`): `approver.mun`, `approver.ded`, `approver.tad`, `reviewer`, `sdf.author`.

On-premise GPU models (Qwen2.5-VL on 2× L40S + BGE-M3 embeddings):

```bash
docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d
```

Enterprise sign-in test directory (then enable LDAP in Administration > Enterprise sign-in, URL `ldap://openldap:1389`):

```bash
docker compose --profile ldap up -d
```

## Local development (no Docker)

Requires Python 3.12, Node 20+, PostgreSQL 14+ (pgvector optional - falls back to array similarity) and Tesseract.

```bash
python3.12 -m venv .venv && .venv/bin/pip install -e libs/idp-common pytest pytest-asyncio -r services/auth-service/requirements.txt -r services/document-intelligence/requirements.txt -r services/llm-gateway/requirements.txt -r services/sdf-registry/requirements.txt reportlab qrcode arabic-reshaper python-bidi
```

```bash
tools/run_local.sh start
```

```bash
npm --prefix frontend install && npm --prefix frontend run dev
```

Dashboard: http://localhost:5173 (Vite proxies `/api/*` exactly like the nginx gateway).

## Submitting an application (Digital UAQ side)

```bash
TOKEN=$(curl -s -u digital-uaq-portal:portal-secret-change-me -d grant_type=client_credentials http://localhost:8080/api/auth/oauth2/token | jq -r .access_token)
```

```bash
python tools/idpclient.py submit SRV02-01 --wait -v
```

API: `POST /api/adj/v1/applications` (BRD 10.2 payload, `?wait=true` for synchronous), `GET /api/adj/v1/applications/{request_id}/decision`
(BRD 10.12), `GET .../status`, webhooks to `callback_url` (HMAC `x-idp-signature`). OpenAPI for each service: `/docs`.

## Tests

```bash
tools/run_e2e.sh
```

This runs the unit tests, resets adjudication state, then the end-to-end suite: all 50 application cases, OAuth2 / PKCE / RBAC,
idempotency, async processing, HITL, webhooks, SDF versioning without redeploy, ledger and audit chains, cross-service traces, and the
document-intelligence playground. Regenerate the data with `python tools/generate_test_data.py`, and the SDF from the BRD with
`python tools/brd_to_sdf.py <BRD.docx>`.

## Adding a service, document type or rule

No code changes: create a draft SDF release (dashboard > SDF releases, or `POST /v1/releases`), add or edit the service
(documents, application fields, rules), let the **rule-compiler agent** propose expressions, validate them, submit, and have an
administrator approve the release with an effective date. Plain-language rules are evaluated by the LLM rule-judge agent and
go to an officer whenever it is not confident. New check functions are one decorated Python function
(`idp_common/dsl/functions.py`), and new agents are an `Agent` subclass added to a pipeline graph. See [docs/sdf-authoring.md](docs/sdf-authoring.md).

## Status and limits of this release

- Verified locally: all services running natively against PostgreSQL 14 with the mock LLM provider (deterministic engines).
  The Docker images, the vLLM / L40S profile and the cloud and Claude providers are configured but were **not run** in this environment.
- The WhatsApp channel and chatbot middleware (FR-020 to FR-022, "Should") are not implemented. The API accepts `channel=whatsapp`.
- 56 of the 628 service rules have curated deterministic expressions (13 pilot services). The rest are LLM-judged until SDF
  authors add expressions with the rule-compiler agent. Rules and parameters marked "To validate" in the BRD still need
  confirmation by the departments (Q-09).
- UAQ registers and Digital UAQ verification are simulated by `integration-mock`. Replace them with real adapters on the same HTTP contracts (Q-11).
