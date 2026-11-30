# 07 — Memorilla Integration (latent semantic memory for prompt-bound phases)

> **Status: optional compressor, disabled by default.** The integration is complete and
> was live-verified on 2026-11-29 (see §6); the operator then disabled the service, so it is
> **off** by default and the pipeline behaves exactly as it did before #49. Enable/disable
> instructions: §8. Tracked as issue **#49**.

## 1. What Memorilla is (verified, sources cited)

**Memorilla: Latent Semantic Memory for LLMs** — Stanford SNAP lab.

- Paper: <https://arxiv.org/abs/2610.21375> (v3) · Project site: <https://memory.stanford.edu/>
- Code: <https://github.com/snap-stanford/memorilla> (Apache-2.0) · Models/data: <https://huggingface.co/memorilla>
- Citation (BibTeX key `fallahpour2026memorilla`):

```bibtex
@article{fallahpour2026memorilla,
  title={Memorilla: Latent Semantic Memory for LLMs},
  author={Fallahpour, Adibvafa and Idehpour, Parsa and Kothapalli, Vignesh and Mounier, Nikita and Wu, Shirley and Pardis, Shayan and Leskovec, Jure},
  journal={arXiv preprint arXiv:2610.21375},
  year={2026}
}
```

**Mechanism.** A trained latent memory module reads an *entire document collection*
and emits a **fixed budget of query-dependent memory tokens** (16 for QA, 8 for
agent history) that a **frozen** LLM consumes. Cost therefore stops scaling with
collection size.

**Authors' reported results** (attributed to the paper — *not* re-measured here):
best mean score 49.68 vs Mem0 / MemoRAG / RAG-50 / full-context across 8
benchmarks (leads on 5); FactKG 84.33% vs 80.43% full context at 108× fewer
document tokens; LaMP-4 18.15 ROUGE-L vs 14.21 (474× fewer); PersonaMem-v2
short-answer 44.60%; TextWorld success 18.6% → 24.2% (GRPO from reward alone);
512 documents answered in 0.74 s vs 19.9 s for full context.

**Engineering facts (verified from the repo README):** Linux + CUDA + Python
3.11; recipes ran on H100 80 GB; first run downloads ~25 GB (Qwen3-8B decoder +
Qwen3-Embedding-4B encoder); API is Python only
(`MemoryVLLM.from_pretrained(...).answer(question, documents, system_prompt)`,
`MemoryModule.from_pretrained(checkpoints/<stage>)`); **no HTTP or MCP server
ships upstream**; pinned vLLM 0.9.1 / transformers 4.53.3 / PyTorch 2.7.0 (three
upstream advisories apply only to untrusted checkpoints).

## 2. Why it fits this pipeline

The pipeline is prompt-bound exactly where Memorilla targets:

| Phase | Today | With Memorilla |
|---|---|---|
| Phase 2 research synthesis (`research_node.llm_synthesizer`) | the whole question + every recalled Hindsight constraint goes into the prompt | constraints compressed to 16 memory tokens (identical payload contract, so it is a drop-in synthesizer) |
| Phase 4 implement/retry feedback (`worktree_dispatcher` `extra_prompt`) | failure history grows across ≤3 attempts | the retry prompt carries a compressed digest of prior failures (documented here; wired when the service is live) |
| Agent sessions | Hindsight recall + manual reading | MCP tools `memorilla_compress` / `memorilla_answer` / `memorilla_health` |

Hindsight stays the durable memory bank and the **recall source**; Memorilla is a
compressor over whatever collection you hand it. The two are complementary, not
alternatives.

## 3. Architecture

```
                    ┌─────────────────────────── Podman: memorilla ───────────────────────────┐
Hindsight recall ──▶│  Memorilla compression service (container/memorilla-service/app.py)     │
(spec.md, gates,    │    upstream Memorilla (MemoryVLLM, frozen Qwen3-8B + memory module)    │
 constraints,       │      ├─ REST  :8899  /health · /v1/compress · /v1/answer                 │
 failure history)   │      └─ MCP   :8898  /mcp  (memorilla_compress/answer/health)           │
                    └───────────────┬────────────────────────────────────────────────────────┘
                                    │
       ┌────────────────────────────┼──────────────────────────────┐
       ▼                            ▼                              ▼
 src/pipeline/memorilla.py   global opencode.json "memorilla"      docs/INSTALL_GUIDE §12
 (research synthesizer)      remote MCP, env-driven          deployment runbook
```

**Hard boundary (AGENTS.md rule 3).** Memorilla never enters the deterministic
gate path: no `tests/gates/**` change, no network/GPU/model call inside offline
verification. It serves prompt-bound phases only — exactly like the research LLM
does today.

## 4. Wire contract (ours, because upstream ships none)

Env contract — one canonical set, same style as `src/pipeline/hindsight.py`:

| Variable | Meaning | Default |
|---|---|---|
| `MEMORILLA_URL` | base URL of the service (REST) | `http://127.0.0.1:8899` |
| `MEMORILLA_MCP_URL` | MCP endpoint for agent sessions | `http://127.0.0.1:8898/mcp` (no trailing slash: the route 307s to `/mcp`) |
| `MEMORILLA_API_KEY` | bearer token (Podman secret `memorilla_api_key`) | — |
| `MEMORILLA_MAX_TOKENS` | memory-token budget | `16` |
| `MEMORILLA_TIMEOUT` | per-request timeout (s) | `60` |

REST: `POST /v1/compress` with `{"query": str, "documents": [str], "max_tokens": int,
"system_prompt": str?}` → `{"query", "documents", "memory_tokens", "text"}`
(validated by `src/pipeline/schemas.py::MemoryCompression`).

MCP tools mirror the REST surface: `memorilla_compress(query, documents,
max_tokens?)`, `memorilla_answer(query, documents, system_prompt?)`,
`memorilla_health()`.

`src/pipeline/memorilla.py` keeps the paths in `ENDPOINT_PATHS` so a contract
change is a one-line edit, exactly like the Hindsight client.

## 5. Deployment (Podman) — CPU by decision, 2026-11-29

**The operator's decision: the model runs on CPU, not GPU.** The reference GPU is
an RTX 4070 SUPER (**12 GB**) and cannot hold Qwen3-8B bf16 (~16 GB) plus the
encoder; the host has **32 CPU cores / 61 GB RAM**, so CPU inference is the
workable path.

Upstream's decode/embed path is vLLM-only (CUDA), so the CPU image installs
upstream **without** `vllm` and the service uses its CPU adapter
(`container/memorilla-service/cpu_backend.py`):

| Component | CPU path | Provenance |
|---|---|---|
| Memory module | `memorilla.memory.MemoryModule` | upstream |
| Memory-token injection + prompt build | `memorilla.llm.inject_memory`, `build_messages`, `apply_chat_template`, `prepare_tokenizer` | upstream |
| Decoder | `memorilla.llm.MemoryLLM` (transformers, `sdpa`, float32) driven by `generate(inputs_embeds=...)` | upstream wrapper, our generation glue |
| Document/question encoder | Qwen3-Embedding-4B via transformers, last-token pooling, L2-normalised | **ours** — an approximation of upstream's vLLM `task="embed"` |

Files: `container/Containerfile.memorilla` (CPU build, torch CPU index, no
vLLM/lightning/datasets), `container/memorilla-service/` (app + cpu_backend +
requirements), Quadlet `~/.config/containers/systemd/memorilla.container`
(standalone on `web_net`, `127.0.0.1:8899`, checkpoints in volume
`memorilla-models`, no GPU device). Runbook: `docs/INSTALL_GUIDE.md` §12.

**Fail-closed by design:** the service starts even when the model cannot be
loaded (too little RAM, download failure, …), `/health` reports
`{"status": "degraded", "detail": "...", "backend": "cpu-transformers"}` and every
tool/REST call returns an explicit error — so neither the pipeline nor an agent
can mistake a missing model for an empty answer.

**Measured on this host (2026-11-29, CPU, 32 cores):** a 3-document
`/v1/compress` call returned a valid `MemoryCompression` (16 memory tokens, digest
on-topic for the query) in **73.5 s** wall-clock, including the model reload from
the volume after a container restart. That is acceptable for one research call per
pipeline run and not for interactive use.

Bugs the fail-closed health surfaced before that (each fixed, each reported
exactly rather than degrading silently): `mcp` 2.x renamed `FastMCP` (pin
`mcp<2`); the MCP sub-app owns the path `/mcp/` internally, so MCP is served on its
own port `:8898`; upstream `MemoryModule.from_pretrained` takes a single path (we
mirror `MemoryVLLM.from_pretrained`'s snapshot_download logic); a missing `Path`
import; `memorilla.data` needs `datasets` even on the inference path; the encoder's
float32 output must be cast to the memory module's bfloat16; and the MCP SDK's
DNS-rebinding protection rejects the proxied Host header unless `memorilla-api.home.arpa`
is in `TransportSecuritySettings.allowed_hosts`.

## 6. Verification status

| Claim | Status |
|---|---|
| Memorilla identity, paper numbers, constraints (§1) | **Verified** against arXiv:2610.21375, the repo README and hf.co/memorilla (2026-11-29) |
| Client behaviour, fail-closed paths, research-graph selection | **Verified** — `pytest tests/pipeline/test_memorilla.py` (offline, mocked HTTP) + full gates green |
| Container build | **[LAB]** — CPU image build log recorded on #49 |
| Client behaviour, fail-closed paths, research-graph selection | **Verified** — `pytest tests/pipeline/test_memorilla.py` (offline, mocked HTTP) + full gates green |
| Live serve + MCP round-trip | **Verified 2026-11-29 [LAB]** — `/health` 200 (`model loaded`, `backend: cpu-transformers`); MCP `initialize` via loopback **and** via `https://memorilla-api.home.arpa/mcp`; `tools/call memorilla_health` → ok; pipeline client `MemorillaClient.from_env().compress(...)` → valid `MemoryCompression` (73.5 s) |
| Encoder-vs-vLLM equivalence | **Not verified** (no CUDA host to compare against) — our CPU encoder approximates upstream's vLLM `task="embed"` |
## 7. Remote models (e.g. NVIDIA-hosted): what works and what cannot

Asked and checked on 2026-11-29. The short answer: **Memorilla itself must run
locally; a hosted model can serve the pipeline's other LLM calls.**

**Why a remote decoder cannot work.** Memorilla's memory tokens are *latent
vectors* placed into the decoder's input embedding stream at the `<|memory|>`
positions — `memorilla/llm.py` (`MemoryLLM`, transformers) and
`memorilla/vllm.py` (`MemoryVLLM`, vLLM) both compute `inputs_embeds` with
`inject_memory(...)` and generate from those embeddings. NVIDIA NIM, OpenAI and
friends expose chat/completions and embeddings endpoints that accept **token ids
and text, never pre-computed prompt embeddings** — so the memory tokens have
nowhere to go. The checkpoint is also decoder-specific (Qwen3-8B), so swapping
in a different hosted decoder would break it twice over.

**Why a remote encoder would be wrong.** The memory module was trained against one
encoder (`Qwen3-Embedding-4B`); its cross-attention expects that embedding space.
NVIDIA's catalog (checked 2026-11-29) hosts *Nemotron Embed* 1B/3.5/8B,
*NV-EmbedQA*, *nvclip* and *embed-qa-4* — no Qwen3-Embedding. A different encoder
silently changes the meaning of every memory token, so the service deliberately
does **not** support remote encoders.

**What a hosted model *is* good for here — and needs no new code.** The pipeline's
own text-in/text-out LLM calls already use the generic OpenAI-compatible contract
(`RESEARCH_LLM_BASE_URL`, `RESEARCH_LLM_API_KEY`, `RESEARCH_LLM_MODEL`), and
NVIDIA NIM is just another provider:

```bash
export RESEARCH_LLM_BASE_URL="https://integrate.api.nvidia.com/v1"   # NVIDIA NIM
export RESEARCH_LLM_API_KEY="<nvapi-…>"                              # keep in the llm_api_key secret
export RESEARCH_LLM_MODEL="qwen/<hosted-qwen-model>"                 # pick from build.nvidia.com
```

That covers research synthesis when Memorilla is not configured, and the same
env shape is what `run_pipeline`/sandbox implement phases use for their LLM.
Memorilla stays the local compressor (Phase 2 with `MEMORILLA_URL`, or the MCP
tools in agent sessions).

**Upgrade path if bigger hardware arrives.** NVIDIA NIM can also run *self-hosted*
in a container on a suitable GPU; that is still a local decoder from this
service's perspective, and the existing backend selection
(`torch.cuda.is_available()` → upstream `MemoryVLLM`) picks it up with no code
change. Until then the CPU build is the working path.

## 8. Optional compressor — disabled by default (2026-11-29)

**What it is in this project:** an *optional* compressor for the prompt-bound phases —
Phase 2 research synthesis (`MEMORILLA_URL` set) and, via MCP tools, agent sessions.
It is **not** a dependency of anything: the pipeline runs identically without it, and the
durable memory bank remains Hindsight.

**Default state = disabled** (operator decision, 2026-11-29):

| Signal | Disabled (default) | Effect |
|---|---|---|
| `memorilla.service` (Quadlet) | disabled, not running, no wants-symlink → does not start at login | `:8899`/`:8898` refuse connections |
| `opencode.json` (global, `~/.config/opencode/opencode.json`) | no `memorilla` MCP entry | sessions never wait on a dead endpoint |
| `MEMORILLA_URL` | not set anywhere | `research_node.default_synthesizer()` selects the LLM path — byte-identical to pre-#49 behaviour |
| `memorilla-models` volume | **kept** (24 GB) | re-enabling needs no re-download |
| Quadlet unit + code + docs | **kept** | re-enabling is a two-command change |

### Enable

```bash
systemctl --user enable --now memorilla.service        # Quadlet: web_net, :8899 REST / :8898 MCP
curl -s http://127.0.0.1:8899/health                   # expect {"status":"ok",...}
# 1) pipeline (Phase 2 research synthesis):
export MEMORILLA_URL="http://127.0.0.1:8899"
# 2) agent sessions: re-add the "memorilla" remote server to the global config
#    (~/.config/opencode/opencode.json, §4) and restart the OpenCode service
#    (new env vars only reach it after a restart)
```

### Disable

```bash
systemctl --user disable --now memorilla.service
unset MEMORILLA_URL                                   # or remove it from the environment
# remove the "memorilla" entry from ~/.config/opencode/opencode.json; the hot-reload drops the tools
```

In either state the contract is the same: fail-closed. With `MEMORILLA_URL` set but the
service unreachable, synthesis raises `SynthesisError` instead of degrading the brief, and
the gates remain the only arbiter of correctness.
