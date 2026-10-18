-- adjudication service: applications, attachments, rule results, evidence ledger, HITL, webhooks
CREATE TABLE IF NOT EXISTS applications (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  request_id       text NOT NULL UNIQUE,
  payload_hash     text NOT NULL,
  service_id       text NOT NULL,
  service_name     text,
  department       text,
  ai_level         text,
  stp_eligible     text,
  sdf_version      text,
  sdf_requested    text,
  channel          text NOT NULL,
  applicant        jsonb NOT NULL,
  application_data jsonb NOT NULL DEFAULT '{}'::jsonb,
  submission_date  timestamptz NOT NULL,
  status           text NOT NULL DEFAULT 'received', -- received | processing | decided | officer_review | closed | failed
  decision         text,         -- engine decision APPROVE | RETURN | REJECT | REFER
  decision_mode    text,         -- auto | recommended
  final_decision   text,
  final_by         text,
  final_at         timestamptz,
  officer_queue    jsonb,
  priority         text,
  confidence       double precision,
  messages         jsonb NOT NULL DEFAULT '[]'::jsonb,
  extracted_data   jsonb NOT NULL DEFAULT '{}'::jsonb,
  response         jsonb,
  model_versions   jsonb,
  processing_ms    double precision,
  trace_id         text,
  callback_url     text,
  error            text,
  attempts         int NOT NULL DEFAULT 0,
  submitted_by     text,
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now(),
  decided_at       timestamptz
);
CREATE INDEX IF NOT EXISTS applications_created_idx ON applications(created_at DESC);
CREATE INDEX IF NOT EXISTS applications_service_idx ON applications(service_id, created_at DESC);
CREATE INDEX IF NOT EXISTS applications_status_idx ON applications(status);

CREATE TABLE IF NOT EXISTS attachments (
  id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  application_id  uuid NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
  attachment_id   text NOT NULL,
  slot_role       text NOT NULL,
  effective_role  text,
  file_name       text,
  mime_type       text,
  size_bytes      bigint,
  sha256          text,
  storage_uri     text,
  analysis_id     text,
  doc_type_id     text,
  classification_confidence double precision,
  document_number text,
  status          text NOT NULL DEFAULT 'pending',
  analysis        jsonb,
  created_at      timestamptz NOT NULL DEFAULT now(),
  UNIQUE (application_id, attachment_id)
);
CREATE INDEX IF NOT EXISTS attachments_sha_idx ON attachments(sha256);
CREATE INDEX IF NOT EXISTS attachments_docno_idx ON attachments(document_number);

CREATE TABLE IF NOT EXISTS rule_results (
  id              bigserial PRIMARY KEY,
  application_id  uuid NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
  run_no          int NOT NULL DEFAULT 1,
  rule_id         text NOT NULL,
  rule_version    int NOT NULL DEFAULT 1,
  class           text NOT NULL,
  scope           text NOT NULL,
  doc_role        text,
  attachment_id   text,
  status          text NOT NULL,
  outcome_on_fail text,
  effective_outcome text,
  confidence      double precision,
  error_code      text,
  evaluation      text,
  reason          text,
  evidence        jsonb NOT NULL DEFAULT '[]'::jsonb,
  message_en      text,
  message_ar      text,
  created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS rule_results_app_idx ON rule_results(application_id, run_no);
CREATE INDEX IF NOT EXISTS rule_results_rule_idx ON rule_results(rule_id, status);
CREATE INDEX IF NOT EXISTS rule_results_code_idx ON rule_results(error_code) WHERE status IN ('FAIL','UNCERTAIN');

CREATE TABLE IF NOT EXISTS evidence_ledger (
  id              bigserial PRIMARY KEY,
  application_id  uuid NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
  seq             int NOT NULL,
  entry_type      text NOT NULL,
  payload         jsonb NOT NULL,
  prev_hash       text NOT NULL,
  hash            text NOT NULL,
  actor           text NOT NULL DEFAULT 'engine',
  created_at      timestamptz NOT NULL DEFAULT now(),
  UNIQUE (application_id, seq)
);

CREATE TABLE IF NOT EXISTS officer_tasks (
  id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  application_id  uuid NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
  service_id      text NOT NULL,
  department      text,
  queue           text NOT NULL,
  priority        text NOT NULL,
  reason          text NOT NULL,           -- REFER | recommended_rejection | recommended_approval | recommended_return | sensitive_action
  recommended_decision text,
  status          text NOT NULL DEFAULT 'open',  -- open | assigned | done | cancelled
  assigned_to     text,
  final_decision  text,
  comment         text,
  due_at          timestamptz,
  created_at      timestamptz NOT NULL DEFAULT now(),
  completed_at    timestamptz
);
CREATE INDEX IF NOT EXISTS officer_tasks_queue_idx ON officer_tasks(status, priority, created_at);

CREATE TABLE IF NOT EXISTS officer_actions (
  id              bigserial PRIMARY KEY,
  application_id  uuid NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
  task_id         uuid,
  actor           text NOT NULL,
  action          text NOT NULL,       -- claim | confirm | override | request_info | comment | reprocess
  from_decision   text,
  to_decision     text,
  reason          text,
  rule_overrides  jsonb,
  created_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS webhook_deliveries (
  id              bigserial PRIMARY KEY,
  application_id  uuid NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
  event_id        text NOT NULL UNIQUE,
  event_type      text NOT NULL,
  url             text NOT NULL,
  payload         jsonb NOT NULL,
  status          text NOT NULL DEFAULT 'pending',  -- pending | delivered | failed
  attempts        int NOT NULL DEFAULT 0,
  last_status     int,
  last_error      text,
  created_at      timestamptz NOT NULL DEFAULT now(),
  delivered_at    timestamptz
);
