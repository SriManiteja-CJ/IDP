CREATE TABLE IF NOT EXISTS calls (
  id             bigserial PRIMARY KEY,
  ts             timestamptz NOT NULL DEFAULT now(),
  provider       text NOT NULL,
  model          text,
  purpose        text,
  caller         text,
  trace_id       text,
  application_id text,
  status         text NOT NULL,
  latency_ms     double precision,
  prompt_tokens  int,
  completion_tokens int,
  has_images     boolean NOT NULL DEFAULT false,
  error          text
);
CREATE INDEX IF NOT EXISTS calls_ts_idx ON calls(ts DESC);
CREATE INDEX IF NOT EXISTS calls_app_idx ON calls(application_id);

CREATE TABLE IF NOT EXISTS settings (
  key        text PRIMARY KEY,
  value      jsonb NOT NULL,
  updated_by text,
  updated_at timestamptz NOT NULL DEFAULT now()
);
