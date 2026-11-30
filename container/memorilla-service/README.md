# Memorilla compression service

Thin wrapper that turns [Memorilla](https://github.com/snap-stanford/memorilla)
(Stanford SNAP, arXiv:2610.21375, Apache-2.0) into a networked service:

| Surface | Path | Consumer |
|---|---|---|
| REST | `GET /health`, `POST /v1/compress`, `POST /v1/answer` | `src/pipeline/memorilla.py` (research synthesis) |
| MCP | `/mcp` (streamable HTTP) — tools `memorilla_compress`, `memorilla_answer`, `memorilla_health` | agent sessions via the global OpenCode config (`~/.config/opencode/opencode.json`) |

## Why a wrapper exists

Upstream exposes only Python APIs (`MemoryVLLM.from_pretrained(...).answer(...)`,
`MemoryModule.from_pretrained(...)`) and ships **no HTTP or MCP server**. This
service defines that contract; it is documented in
[`docs/07_Memorilla_Integration.md`](../../docs/07_Memorilla_Integration.md).

## Run (Podman, CPU)

```bash
# build from the repo root (the Containerfile COPYs container/memorilla-service/)
podman build -t localhost/memorilla-service:latest -f container/Containerfile.memorilla .
systemctl --user start memorilla.service          # Quadlet: web_net, 127.0.0.1:8899
curl -s http://127.0.0.1:8899/health              # {"status": "...", "backend": "cpu-transformers"}
# MCP on its own port (8898) — POST /mcp (no trailing slash; /mcp/ 307-redirects)
curl -s -X POST http://127.0.0.1:8898/mcp \
  -H 'content-type: application/json' -H 'accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"probe","version":"0.1"}}}'
```

Env: `MEMORILLA_TASK` (default `pmv2`), `MEMORILLA_MODEL`
(default `memorilla/Memorilla-Qwen3-8B`), `MEMORILLA_CHECKPOINT` (local path,
overrides the HF model), `MEMORILLA_MAX_TOKENS` (default `16`),
`MEMORILLA_MAX_NEW_TOKENS` (default 256).

## CPU, by decision

The homelab GPU (RTX 4070 SUPER, 12 GB) cannot hold Qwen3-8B bf16 plus the
encoder, so the image is CPU-only (torch CPU index, **no vLLM**) and the service
uses `cpu_backend.py`: upstream `MemoryModule` + `MemoryLLM` (transformers, SDPA)
for the frozen decoder, plus a CPU encoder of our own (Qwen3-Embedding-4B,
last-token pooling) that approximates upstream's vLLM `task="embed"` path —
numeric equivalence with the GPU path is **not** verified (no CUDA host). If a
CUDA GPU is present, the service switches back to upstream `MemoryVLLM`.

## Fail-closed behaviour

The service starts even when the model cannot be loaded (RAM, download, …).
`/health` returns `{"status": "degraded", "detail": "..."}` and every tool/REST
call returns an explicit error, so neither the pipeline nor an agent can mistake
a missing model for an empty answer.