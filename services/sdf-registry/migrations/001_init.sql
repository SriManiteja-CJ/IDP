-- SDF registry: versioned releases of the Service Definition File (BRD 10, FR-014)
CREATE TABLE IF NOT EXISTS releases (
  id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  version         text NOT NULL UNIQUE,
  status          text NOT NULL DEFAULT 'draft',     -- draft | submitted | approved | retired
  effective_from  timestamptz,
  notes           text,
  parent_id       uuid REFERENCES releases(id),
  created_by      text NOT NULL,
  created_at      timestamptz NOT NULL DEFAULT now(),
  submitted_by    text,
  submitted_at    timestamptz,
  approved_by     text,
  approved_at     timestamptz,
  content_hash    text
);

CREATE TABLE IF NOT EXISTS entities (
  release_id  uuid NOT NULL REFERENCES releases(id) ON DELETE CASCADE,
  kind        text NOT NULL,     -- service | doc_type | parameter | list | global_rule | error_code
  key         text NOT NULL,
  version     int  NOT NULL DEFAULT 1,
  body        jsonb NOT NULL,
  hash        text NOT NULL,
  updated_by  text,
  updated_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (release_id, kind, key)
);
CREATE INDEX IF NOT EXISTS entities_kind_idx ON entities(release_id, kind);

CREATE TABLE IF NOT EXISTS entity_history (
  id          bigserial PRIMARY KEY,
  release_id  uuid NOT NULL,
  kind        text NOT NULL,
  key         text NOT NULL,
  version     int NOT NULL,
  change_type text NOT NULL,   -- create | update | delete
  body        jsonb,
  changed_by  text,
  changed_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS entity_history_idx ON entity_history(kind, key, changed_at DESC);

CREATE TABLE IF NOT EXISTS rule_proposals (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  service_id    text NOT NULL,
  rule_id       text NOT NULL,
  condition     text NOT NULL,
  expression    text,
  valid         boolean NOT NULL DEFAULT false,
  validation    jsonb,
  method        text NOT NULL,   -- llm | heuristic
  rationale     text,
  created_by    text,
  created_at    timestamptz NOT NULL DEFAULT now(),
  accepted      boolean
);
