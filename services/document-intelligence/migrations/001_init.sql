-- requires: vector
CREATE TABLE IF NOT EXISTS analyses (
  id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  attachment_id      text,
  application_id     text,
  slot_role          text,
  file_name          text,
  format             text,
  size_bytes         bigint,
  sha256             text,
  storage_uri        text,
  expected_doc_type  text,
  doc_type_id        text,
  classification_confidence double precision,
  status             text NOT NULL DEFAULT 'running',  -- running | done | error
  error              text,
  result             jsonb,
  processing_ms      double precision,
  trace_id           text,
  requested_by       text,
  created_at         timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS analyses_app_idx ON analyses(application_id);
CREATE INDEX IF NOT EXISTS analyses_created_idx ON analyses(created_at DESC);
CREATE INDEX IF NOT EXISTS analyses_sha_idx ON analyses(sha256);

CREATE TABLE IF NOT EXISTS feedback (
  id            bigserial PRIMARY KEY,
  analysis_id   uuid NOT NULL REFERENCES analyses(id) ON DELETE CASCADE,
  kind          text NOT NULL,            -- doc_type | field
  field         text,
  predicted     jsonb,
  corrected     jsonb,
  correct       boolean NOT NULL,
  given_by      text,
  created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS doc_type_embeddings (
  doc_type_id  text PRIMARY KEY,
  content      text NOT NULL,
  content_hash text NOT NULL,
  embedding    vector(1024) NOT NULL,
  updated_at   timestamptz NOT NULL DEFAULT now()
);
-- vector_index
CREATE INDEX IF NOT EXISTS doc_type_embeddings_hnsw ON doc_type_embeddings USING hnsw (embedding vector_cosine_ops);
