# Deployment

## Target infrastructure (BRD A-02)

Dual Intel Xeon Platinum 8450+, 512 GB RAM, **2× NVIDIA L40S (48 GB)**, 2 TB NVMe, in the UAQ data centre (no external data transfer).

| Component | Placement | Notes |
|---|---|---|
| vLLM: Qwen2.5-VL-32B-Instruct, BF16, tensor parallel 2 | both GPUs | ~66 GB weights plus KV cache at `--gpu-memory-utilization 0.92`. Throughput options: `Qwen/Qwen2.5-VL-32B-Instruct-AWQ`, or `Qwen/Qwen2.5-VL-7B-Instruct` with one replica per GPU (TP=1, two vLLM services). |
| BGE-M3 embeddings (TEI) | CPU | 1024-dimension multilingual vectors for the pgvector library index |
| PostgreSQL 16 + pgvector | NVMe | daily base backups + WAL archiving; one-year retention (NFR-007/008) |
| MinIO | NVMe | versioned bucket; `STORAGE_ENCRYPTION_KEY` for AES-256-GCM at rest |
| services | CPU | 2+ replicas each for availability; document intelligence scales with CPU cores (OCR, rendering) |

## Steps

1. Download the model weights on a connected machine (`huggingface-cli download Qwen/Qwen2.5-VL-32B-Instruct BAAI/bge-m3`), copy them to
   `MODELS_DIR`, and set `HF_HUB_OFFLINE=1`.
2. Copy `.env.example` to `.env`. Generate new values for every secret, and set `ALLOW_CLOUD=false`, `ALLOW_PASSWORD_GRANT=false` and `SEED_DEMO_USERS=false`.
3. Run `docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d`.
4. TLS / mTLS: install the UAQ PKI certificates (or `deploy/certs/gen-certs.sh` for testing), copy `deploy/nginx/mtls.conf.example` to `tls.conf`,
   and enable the include in `deploy/nginx/nginx.conf`.
5. Register the Digital UAQ client: Administration > OAuth clients > rotate the secret of `digital-uaq-portal`, and give it to Digital UAQ IT along with the
   client certificate.
6. Optionally configure enterprise sign-in (Administration > Enterprise sign-in): LDAP URL, bind DN, base DN, user filter and group → role map.
7. Replace `integration-mock` with the real register and Digital UAQ verification adapters, keeping the HTTP contracts (Q-11).
8. Shadow mode (BRD R-05): keep every service at `stp_eligible = No` until the departments validate the rules, then enable STP per service in a new SDF release.

## Switching AI providers

`LLM_PROVIDER=local|cloud|anthropic|mock` sets the default; administrators can switch at runtime (Administration > AI models), and every
switch is audited. Cloud providers require `ALLOW_CLOUD=true` and are meant for testing only. With `LLM_FALLBACK=mock`, development keeps
working when the GPU server is down: agents fall back to their deterministic engines, and plain-language rules return REFER.

## Operations

- **Health:** each service exposes `/health`, `/ready` and Prometheus `/metrics`.
- **Logs:** structured JSON on stdout, with `request_id` and `trace_id` on every line.
- **Traces:** the dashboard's Agent traces page, or `telemetry.spans` queried with SQL.
- **Backups:** `pg_dump` per schema, plus MinIO bucket replication.
