# Local Lab Installation Guide: Research & Scientific Coding Agentic Pipeline

Deploy the pipeline on a single local machine (Linux / WSL2). Parts **1–5** were
executed and verified on a Fedora 45 host (rootless Podman 6.2, Python 3.11 via
`uv`); **Parts 6–7** were live-verified on 2026-11-28: Hindsight runs on
rootless Podman (a `podman pod` with a local Ollama LLM — no k3s/kind cluster
needed; the kubectl path in §6 remains the Kubernetes alternative), the GitHub
MCP uses GitHub's official remote server, and all four OpenCode MCP servers
(`browse`, `github`, `hindsight`, `podman-proxy`) connect — see Part 11 for
podman-proxy.

> TL;DR: clone → `uv venv` + `pip install -e ".[dev]"` → build the sandbox image
> → `scripts/gates/verify_task.sh <task_id>` (host) or
> `scripts/sandbox/run_worktree_sandbox.sh <task> <worktree> verify` (offline,
> in-container). Two commands, and the deterministic gate layer is live.

---

## 1. Prerequisites

| Tool | Why | Check |
|---|---|---|
| `git` | repo + worktrees | `git --version` |
| `gh` | GitHub is the system of record | `gh auth status` → account with `repo` **and** `project` scopes |
| Podman (rootless) | Phase 4 sandbox | `podman version` ≥ 6; `podman info --format '{{.Host.Security.Rootless}}'` → `true` |
| `uv` | Python env management | `uv --version` |
| Python 3.11 | runtime | `uv python find 3.11` |
| `kubectl` (+ k3s/kind) | only for the Kubernetes Hindsight path (§6b) | `kubectl get nodes` |
| `bun` (or Node 20 + npm) | gate-guard TypeScript checks | `bun --version` / `node --version` |

```bash
# Fedora / RHEL
sudo dnf install -y git gh podman python3.11 python3.11-devel jq curl
curl -LsSf https://astral.sh/uv/install.sh | sh          # uv
# WSL2 / Ubuntu: same list via apt (see the git history of this file for apt lines)

# subuid/subgid ranges must exist for your user (rootless Podman)
grep "^${USER}:" /etc/subuid /etc/subgid
```

## 2. Clone and verify the gate baseline

```bash
git clone https://github.com/wgayton/agentic-workflow-tool.git
cd agentic-workflow-tool

uv venv --python 3.11 .venv
uv pip install --python .venv/bin/python -e ".[dev]"      # numpy/pandas/pandera/hypothesis/pytest + ruff/mypy
uv pip install --python .venv/bin/python openpyxl         # only to edit 05_Pipeline_Task_Tracker.xlsx

.venv/bin/python -m ruff check src/ tests/
.venv/bin/python -m mypy src/
.venv/bin/python -m pytest tests/ -q                       # expected: all green
```

One-shot per-task gate (JUnit report to `reports/`):

```bash
bash scripts/gates/verify_task.sh task-01-solver          # also: task-data-schema, task-core-solver
```

## 3. Build the sandbox image (once per machine)

```bash
podman build -t localhost/sci-agent-sandbox:latest -f container/Containerfile.agent .
podman run --rm --network=none localhost/sci-agent-sandbox:latest \
  python -c "import yaml,pandera,hypothesis,pydantic; print('py-ok')"
```

The image is Python 3.11 + the scientific stack + `pyyaml` (required by `mypy`
inside the container) + Node/TypeScript + the OpenCode CLI.

## 4. Run gates inside the sandbox (offline, read-only gates)

```bash
mkdir -p ../worktrees/task-01-solver
git archive HEAD | tar -x -C ../worktrees/task-01-solver
./scripts/sandbox/run_worktree_sandbox.sh task-01-solver ../worktrees/task-01-solver verify
# usage: <TASK_ID> <WORKTREE_PATH> [gate_authoring|implement|verify]
```

- `verify` → `--network=none`, `ruff` + `mypy` + `pytest tests/gates/`, `tests/gates` and `specs` mounted `:ro,Z`.
- `implement` → allowlisted network via slirp4netns, runs `opencode run` (needs an LLM provider).
- `gate_authoring` → agent may write `tests/gates/**` + `specs/**`, never `src/**`.
- `PIPELINE_PHASE` (`GATE_AUTHORING`/`IMPLEMENTATION`/`VERIFY`) is exported by the launcher / dispatcher and enforced by `.opencode/plugins/gate-guard.ts`.

## 5. Kubernetes-style pod (optional, same image)

```bash
mkdir -p /tmp/agentic-worktree/worktree && git archive HEAD | tar -x -C /tmp/agentic-worktree/worktree
# SELinux hosts (Fedora/RHEL): podman kube play does not relabel hostPath volumes
chcon -R -t container_file_t -l s0 /tmp/agentic-worktree/worktree
podman kube play --userns=keep-id container/sandbox-pod.yaml
podman logs sci-agent-sandbox-agent-runner          # expect the gate suite to pass offline
podman pod rm -f sci-agent-sandbox
```

Kubernetes needs no relabel step (fsGroup/MCS handles it): `kubectl apply -f container/sandbox-pod.yaml`.

## 6. Memory service (Hindsight) — rootless Podman + external Postgres (verified 2026-11-29)

Hindsight needs an LLM for memory extraction. On the reference machine the
service runs in a rootless Podman **pod** with a local Ollama backend — no
hosted-LLM key and no Kubernetes cluster. (The `latest` image otherwise
requires `HINDSIGHT_API_LLM_API_KEY` at startup and exits without it.)

> **The memory store is an external, shared PostgreSQL server, not the embedded
> one** (issue #47, verified 2026-11-29). Hindsight's embedded pg0 store writes to
> `/home/hindsight/.pg0` **inside the container's writable layer**, so *any*
> container/pod recreate (`podman pod rm`, image update, Quadlet edit +
> `daemon-reload`, `--network` change) destroys every memory. `pgdata` on the
> shared Postgres is the durable store; see §6c for persistence, backups and the
> verification commands. The old `hindsight-data` volume is **not** the database
> — it is the document/file path.

#### GPU support (verified 2026-11-28: RTX 4070 SUPER, qwen3:4b at 100% GPU)

Ollama runs CPU-only unless the container is given GPU devices. Detect and wire
the GPU first; the `podman run` for `ollama` below then gets the extra flags.

```bash
# 1. detect hardware
lspci | grep -iE 'vga|3d'                    # NVIDIA → CUDA path below; AMD → ROCm path
nvidia-smi -L                                # must list the GPU (see §10 driver-mismatch gotcha)

# 2. NVIDIA: generate the CDI spec (one-time; repeat after driver updates)
mkdir -p ~/.cdi
nvidia-ctk cdi generate --output="$HOME/.cdi/nvidia.yaml"

# 3. start ollama with the CDI device (replaces the plain run in the next block):
#    --device nvidia.com/gpu=all -e NVIDIA_DRIVER_CAPABILITIES=compute,utility

# 4. verify (after the container is up)
podman exec ollama nvidia-smi -L                                        # GPU visible in-container
podman exec ollama ollama run qwen3:4b "hi" > /dev/null 2>&1
podman exec ollama ollama ps                                            # PROCESSOR column → GPU share
```

Fedora requirements (NVIDIA): the proprietary driver + `nvidia-container-toolkit`
(provides `nvidia-ctk`, `dnf install nvidia-container-toolkit`). For rootless
podman, if device access is denied: `sudo setsebool -P container_use_devices true`.
An **AMD** GPU uses the `docker.io/ollama/ollama:rocm` image instead with
`--device /dev/kfd --device /dev/dri` (no CDI spec needed). Without a GPU, omit
the flags — CPU inference works as-is.

#### Auto-start on login (Quadlet — verified 2026-11-28)

The pod is managed by systemd **user** units, so it survives reboots and restarts
failed containers. Four files in `~/.config/containers/systemd/` (the Postgres
unit is standalone — it is shared with future services such as `memorilla`):

```ini
# hindsight-pod.pod
[Unit]
Description=Hindsight memory service pod (API+MCP 30888, UI 9999)
[Pod]
PodName=hindsight-pod
# REQUIRED for the proxy routes (§11): pod DNS name must resolve from caddy
Network=web_net
PublishPort=127.0.0.1:30888:8888
PublishPort=127.0.0.1:9999:9999
[Install]
WantedBy=default.target

# ollama.container
[Container]
ContainerName=ollama
Pod=hindsight-pod.pod
Image=docker.io/ollama/ollama:latest
Volume=ollama-data:/root/.ollama
AddDevice=nvidia.com/gpu=all
Environment=NVIDIA_DRIVER_CAPABILITIES=compute,utility
[Service]
Restart=on-failure
RestartSec=5
[Install]
WantedBy=default.target

# hindsight-server.container
[Container]
ContainerName=hindsight-server
Pod=hindsight-pod.pod
Image=ghcr.io/vectorize-io/hindsight:latest
Volume=hindsight-data:/var/lib/hindsight
# Memory DB: shared external Postgres (issue #47). The URL carries the password,
# so it is a Podman secret mounted as an env var — never written to a unit file.
Secret=hindsight_db_url,type=env,target=HINDSIGHT_API_DATABASE_URL
# Embedding/rerank model cache (also in the container layer otherwise).
Volume=hindsight-models:/home/hindsight/.cache/huggingface
Environment=HINDSIGHT_BANK_ID=sci-pipeline
Environment=HINDSIGHT_DATA_DIR=/var/lib/hindsight
Environment=HINDSIGHT_API_LLM_PROVIDER=ollama
Environment=HINDSIGHT_API_LLM_MODEL=qwen3:4b
Environment=HINDSIGHT_API_LLM_BASE_URL=http://localhost:11434
Secret=hindsight_api_key,type=env,target=HINDSIGHT_API_KEY
[Service]
Restart=on-failure
RestartSec=5
[Install]
WantedBy=default.target

# postgres.container — standalone (not in hindsight-pod): shared memory DB
[Unit]
Description=Shared PostgreSQL 18 + pgvector (Hindsight memory store; future services)
After=network-online.target
Wants=network-online.target

[Container]
ContainerName=postgres
Image=docker.io/pgvector/pgvector:pg18
Network=web_net
PublishPort=127.0.0.1:5432:5432
# PG18+ images: mount at /var/lib/postgresql so data lands in <version>/docker
Volume=pgdata:/var/lib/postgresql
# POSTGRES_PASSWORD only applies on first init of a fresh volume
Secret=pg_postgres_password,type=env,target=POSTGRES_PASSWORD
HealthCmd=pg_isready -U postgres -d hindsight
HealthInterval=30s
HealthRetries=5
HealthStartPeriod=30s
[Service]
Restart=on-failure
RestartSec=5
[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload
systemctl --user start ollama.service hindsight-server.service
loginctl enable-linger "$USER"          # run the units at boot without a login session
```

Quadlet gotchas hit live:

- **`Pod=` references the file, not the unit**: `Pod=hindsight-pod.pod`. Using the
  generated unit name (`hindsight-pod-pod.service`) is rejected with
  *"pod … is not Quadlet based"*.
- **`systemctl --user enable` fails on generated units** (*"transient or
  generated"*) — boot enablement comes from the `[Install]` sections (the
  generator writes `default.target.wants` symlinks). Use `daemon-reload` +
  `start`, matching the caddy quadlet gotcha in Part 11.
- Migrating from manual `podman run` containers: `podman rm -f` them first, or
  the quadlet start collides on container names.

### 6a. Rootless Podman (verified path)

```bash
# secret + volumes (the key value is piped, never displayed)
grep -oP '(?<=HINDSIGHT_API_KEY=")[^"]+' ~/.bash_profile | podman secret create hindsight_api_key -
podman volume create ollama-data
podman volume create hindsight-data        # document/file storage, NOT the memory DB
podman volume create pgdata                # THE memory DB (external Postgres)
podman volume create hindsight-models      # embedding/rerank model cache

# shared Postgres first (issue #47): memory DB for Hindsight and future services
PW=$(openssl rand -hex 24)
printf '%s' "$PW" | podman secret create pg_postgres_password -
printf 'postgresql://hindsight:%s@postgres:5432/hindsight' "$PW" | podman secret create hindsight_db_url -
podman run -d --name postgres --network web_net -p 127.0.0.1:5432:5432 \
  -v pgdata:/var/lib/postgresql \
  --secret pg_postgres_password,type=env,target=POSTGRES_PASSWORD \
  docker.io/pgvector/pgvector:pg18
# wait until healthy, then create the Hindsight role/db and pre-create extensions
podman exec -e PGPASSWORD="$PW" postgres psql -U postgres -d postgres -v pw="$PW" -q <<'SQL'
create role hindsight with login password :'pw';
alter database hindsight owner to hindsight;
SQL
podman exec -e PGPASSWORD="$PW" postgres psql -U postgres -d hindsight -q \
  -c 'create extension if not exists vector;' -c 'create extension if not exists pg_trgm;'

# the pod: API+MCP on 127.0.0.1:30888, web UI on 127.0.0.1:9999
# --network web_net is REQUIRED for the proxy routes (§11): pod DNS name
# "hindsight-pod" must resolve from the caddy container; pasta-mode pods
# (the default network) are unreachable from other containers.
podman pod create --name hindsight-pod --network web_net -p 127.0.0.1:30888:8888 -p 127.0.0.1:9999:9999

podman run -d --pod hindsight-pod --name ollama \
  -v ollama-data:/root/.ollama docker.io/ollama/ollama:latest
podman exec ollama ollama pull qwen3:4b                            # 2.5 GB, one-time

podman run -d --pod hindsight-pod --name hindsight-server \
  -v hindsight-data:/var/lib/hindsight \
  -v hindsight-models:/home/hindsight/.cache/huggingface \
  -e HINDSIGHT_BANK_ID=sci-pipeline \
  -e HINDSIGHT_DATA_DIR=/var/lib/hindsight \
  -e HINDSIGHT_API_LLM_PROVIDER=ollama \
  -e HINDSIGHT_API_LLM_MODEL=qwen3:4b \
  -e HINDSIGHT_API_LLM_BASE_URL=http://localhost:11434 \
  --secret hindsight_db_url,type=env,target=HINDSIGHT_API_DATABASE_URL \
  --secret hindsight_api_key,type=env,target=HINDSIGHT_API_KEY \
  ghcr.io/vectorize-io/hindsight:latest
```

Copying an existing model cache into `hindsight-models` must leave it owned by
the container user, or the app exits with an opaque `PermissionError` while
downloading `hs-rerank-1`: seed it with
`podman run --rm -v hindsight-models:/dest <any-image> sh -c 'tar -C /src -xf cache.tar -C /dest && chown -R 1000:1000 /dest'`
(or let the fresh volume re-download once).

Same-pod containers share `localhost`, which is why the LLM base URL is
`http://localhost:11434`. To use a hosted provider instead, run Ollama out of
the pod and set `HINDSIGHT_API_LLM_PROVIDER` + `HINDSIGHT_API_LLM_API_KEY`
(from a second podman secret) to your provider. `--secret ...,type=env,target=`
is the Podman equivalent of the K8s `secretKeyRef`.

Checks:

```bash
podman ps --format '{{.Names}} {{.Status}}' | grep -E 'hindsight|ollama'
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:30888/mcp/sci-pipeline/   # → 200
```

### 6b. Kubernetes (alternative)

```bash
kubectl apply -f k8s/hindsight.yaml                       # namespace sci-pipeline, service hindsight-service:8888
kubectl -n sci-pipeline rollout status deploy/hindsight-server
kubectl -n sci-pipeline port-forward svc/hindsight-service 30888:8888   # ClusterIP → localhost
```

### Env contract — one canonical set

| Variable | Meaning | Default |
|---|---|---|
| `HINDSIGHT_URL` | base URL for `src/pipeline/hindsight.py` | `http://127.0.0.1:30888` (in-cluster: `http://hindsight-service.sci-pipeline:8888`) |
| `HINDSIGHT_MCP_URL` | OpenCode MCP endpoint — **per bank** (`/mcp/{bank_id}/`) | `http://127.0.0.1:30888/mcp/sci-pipeline/` |
| `HINDSIGHT_API_KEY` | bearer token (not enforced by `latest`; loopback-only binding mitigates) | — (Podman/K8s secret key `hindsight_api_key`) |
| `HINDSIGHT_API_DATABASE_URL` | memory DB connection (`postgresql://hindsight:<pw>@postgres:5432/hindsight`) | unset → embedded pg0 **in the container layer (not durable)**; always set it |
| `HINDSIGHT_BANK_ID` | memory bank | `sci-pipeline` |

> The MCP URL **must** include the bank segment — `/mcp` without `{bank_id}` is
> not a valid endpoint.

Secrets (canonical names; never commit them):

```bash
printf '%s' "$(gh auth token)" | podman secret create github_token -
printf '%s' "$HINDSIGHT_API_KEY" | podman secret create hindsight_api_key -
printf '%s' "$LLM_API_KEY"        | podman secret create llm_api_key -   # hosted-LLM path only
# external Postgres (issue #47): the superuser password and the full DB URL,
# which contains the password — both are secrets, never unit files or the repo
printf '%s' "$PG_PASSWORD"                          | podman secret create pg_postgres_password -
printf 'postgresql://hindsight:%s@postgres:5432/hindsight' "$PG_PASSWORD" | podman secret create hindsight_db_url -
```

kubectl -n sci-pipeline create secret generic sci-pipeline-secrets \
  --from-literal=HINDSIGHT_API_KEY="$HINDSIGHT_API_KEY" \
  --from-literal=GITHUB_TOKEN="$(gh auth token)" \
  --from-literal=LLM_API_KEY="$LLM_API_KEY" \
  --from-literal=HINDSIGHT_DATABASE_URL="postgresql://hindsight:<pw>@hindsight-postgres:5432/hindsight"
```

K8s equivalent — `k8s/hindsight.yaml` now deploys the Postgres service too and
mounts the `HINDSIGHT_DATABASE_URL` key into `HINDSIGHT_API_DATABASE_URL`
(keys: `HINDSIGHT_API_KEY`, `GITHUB_TOKEN`, `LLM_API_KEY`, `HINDSIGHT_DATABASE_URL`).

> Verified live: the **MCP** endpoint passed a retain → recall round-trip
> (extraction by `qwen3:4b`, re-scored retrieval via the MCP tools) on
> 2026-11-28. The **REST** paths in `src/pipeline/hindsight.py`
> (`ENDPOINT_PATHS`) were checked against a live v1.3.0 deployment on
> 2026-11-29 and **do not work** — `/v1/banks/{bank_id}/memories` returns 404.
> The real API is:
>
> | Use | Path |
> |---|---|
> | retain | `POST /v1/default/banks/{bank_id}/memories` — body `{"items":[{"content":…,"tags":[…],"metadata":{…}}],"async":false}` |
> | recall | `POST /v1/default/banks/{bank_id}/memories/recall` — body `{"query":…,"tags":[…],"tags_match":"all"}` |
> | list | `GET /v1/default/banks/{bank_id}/memories/list` |
>
> Machine-readable surface: `GET /openapi.json` (FastAPI). Until
> `src/pipeline/hindsight.py` is corrected (issue #18), the pipeline's
> negative-constraint sink falls back to `reports/*.jsonl`.

### 6c. Persistence, migration and backups (verified 2026-11-29)

**What lives where** (this was the #47 bug — do not re-introduce it):

| Data | Location | Durable across a container recreate? |
|---|---|---|
| Memories, observations, entities, links, pages, mental models | external Postgres `postgres` container, volume `pgdata` (`/var/lib/postgresql/18/docker`) | **Yes** (named volume) |
| Embedding/rerank models | `hindsight-models` volume (`/home/hindsight/.cache/huggingface`) | **Yes** |
| Ingested documents / files | `hindsight-data` volume (`/var/lib/hindsight`, `HINDSIGHT_DATA_DIR`) | **Yes** — but currently empty (`file_storage` 0 rows) |
| Anything else in the hindsight-server container | container writable layer | **No** |

Verify it yourself — this probe was used live (write a file, real recreate, check):

```bash
podman exec hindsight-server sh -c 'echo probe > /var/lib/hindsight/persistence-probe.txt'
systemctl --user stop hindsight-server.service && podman rm -f hindsight-server
systemctl --user start hindsight-server.service
podman exec hindsight-server cat /var/lib/hindsight/persistence-probe.txt   # must still exist
podman exec hindsight-server sh -c 'pgrep -af "pg0.*postgres" || echo "no embedded pg0 process"'
```

**Backups** — `scripts/hindsight/backup.sh` (systemd user timer
`hindsight-backup.timer`, daily 03:30, keeps 3 generations):

```bash
systemctl --user start hindsight-backup.service        # proof run
journalctl --user -u hindsight-backup.service -n 12    # start/done lines, elapsed
ls ~/backups/hindsight                                 # <UTC timestamp>/ per run
```

Each run writes `<bank>-export.zip` (app-level, portable, embeddings re-derived
on import) and `db-backup.zip` (logical dump — the crash-consistent artifact),
plus a pre-flight snapshot and `SHA256SUMS`; both zips are integrity-checked
inside the run. The script is bounded end-to-end (`HINDSIGHT_BACKUP_DEADLINE`,
per-call `timeout`, `curl --max-time`, capped poll loops, `flock`) so it cannot
hang the timer.

**Restore** (run inside the container; the archive must not collide with an
existing bank id — import restores a whole bank, it does not merge):

```bash
podman cp ~/backups/hindsight/<TS>/sci-pipeline-export.zip hindsight-server:/home/hindsight/
podman exec hindsight-server sh -c 'cd /app && ./api/.venv/bin/python -m hindsight_api.admin.cli \
  import-bank -a /home/hindsight/sci-pipeline-export.zip --include-history'
# full-database fallback (WARNING: deletes existing data in the target schema):
podman exec hindsight-server sh -c 'cd /app && ./api/.venv/bin/python -m hindsight_api.admin.cli \
  restore /home/hindsight/db-backup.zip --yes'
```

Other admin commands: `run-db-migration`, `repair-bank`, `rename-bank`,
`reembed`, `export-bank`, `worker-status` — see
`python -m hindsight_api.admin.cli --help` in the container.

**Always rehearse a restore before you rely on it**: import into a throwaway
bank with `import-bank --target-bank <scratch-id>`, compare `fact_count` and the
tag list against the pre-flight snapshot, then delete the scratch bank
(`curl -X DELETE .../v1/default/banks/<id>`). Derived structures (links,
observations) are rebuilt on import, so compare `fact_count` and tags — exact
byte-equality of vectors is not preserved.

## 7. OpenCode, plugins and MCP

`opencode.json` (repo root) registers the pipeline plugins only (gate-guard +
hindsight). The MCP servers are **global** — `~/.config/opencode/opencode.json`
(promoted 2026-11-30, absolute paths for local servers, env-var secrets only):

```bash
bun install                                    # @opencode-ai/plugin, typescript, @types/node
bunx tsc --noEmit -p tsconfig.json             # gate-guard compiles
bun test ./tests/plugins/gate_guard.test.ts    # 4 pass / 17 assertions
```

MCP endpoints come from env: `HINDSIGHT_MCP_URL`, `HINDSIGHT_API_KEY`,
`GH_TOKEN`. The global config uses the OpenCode **V2** shape: servers under
`mcp.servers`, `{env:NAME}` substitution (the older `${env:}` form is *not*
substituted), and `protocol: "legacy"` for classic stdio servers. Global
registration verified 2026-11-30: `opencode mcp list` reports all four servers
connected from the repo, from `$HOME`, and from `/tmp` (project-independent).

The GitHub MCP is **GitHub's official remote server** — no Node/npm/bunx and no
local package needed:

```jsonc
"github": {
  "type": "remote",
  "url": "https://api.githubcopilot.com/mcp/",
  "oauth": false,                                   // header-auth remotes must disable OAuth
  "headers": {
    "Authorization": "Bearer {env:GH_TOKEN}",
    "X-MCP-Toolsets": "default,projects,actions"    // default = context, repos, issues, pull_requests, users
  }
}
```

- Use a **classic** PAT (`repo` + `project` scopes are sufficient) — fine-grained
  PATs cannot access Projects v2 boards owned by a user account (GitHub-documented
  limitation).
- The archived npm package `@modelcontextprotocol/server-github` is unmaintained
  ("no security guarantees") — do not reintroduce it via `npx` or `bunx`.

### 7.1 Hindsight harness plugin (`.opencode/plugins/hindsight/`)

Beyond the Hindsight **MCP** server (registered in the global OpenCode config,
provides the native `hindsight_*` tools), the repo ships an OpenCode **plugin** that wires the
harness itself to the memory bank:

1. **Recall-on-prompt** — when a session's context is assembled, memories relevant
   to the latest user prompt are recalled and injected into the system prompt
   (once per distinct prompt).
2. **Auto-retain on idle** — when a session goes idle, new turns are appended to a
   per-session document (`document_id: opencode-session-<sessionID>`) in the bank.
3. **Agent tools** — `hindsight_recall` / `hindsight_retain` for explicit
   search/storage of verified approaches and `negative_constraint` lessons.

The service is **optional**: every call is fail-safe (per-request timeout,
circuit breaker after 3 consecutive failures with a 10-minute cooldown), so
OpenCode runs normally with Hindsight down or unset.

```bash
bun install                                    # adds @opencode/plugin 2.4.2
bunx tsc --noEmit -p tsconfig.json             # gate-guard.ts + hindsight/index.ts compile
bun test ./tests/plugins/gate_guard.test.ts    # 4 pass / 17 assertions
```

Plugin configuration (env, read at plugin setup):

| Variable | Default | Effect |
|---|---|---|
| `HINDSIGHT_URL` | `http://127.0.0.1:8888` | Base URL of `hindsight-api`; derived from `HINDSIGHT_MCP_URL` when unset |
| `HINDSIGHT_BANK_ID` | `sci-pipeline` | Memory bank used for recall/retain |
| `HINDSIGHT_API_KEY` | *(none)* | Bearer token when the server requires auth |
| `HINDSIGHT_CONTEXT_RECALL` | `true` | `false` disables system-prompt injection |
| `HINDSIGHT_AUTO_RETAIN` | `true` | `false` disables idle-time retention |
| `HINDSIGHT_TIMEOUT_MS` | `8000` | Per-request timeout (retain allows ≥30 s, fact extraction is LLM-backed) |

REST endpoints used (Hindsight 1.3): `POST /v1/default/banks/{bank}/memories`
(retain) and `POST /v1/default/banks/{bank}/memories/recall` (recall).

`@opencode/plugin` is **pinned**: the package changed its plugin API shape twice
(2.0–2.3 = Effect-style `define({ effect })`, 2.4.x = promise-style
`define({ setup })`), so an unpinned `latest` would break this plugin on the next
release. Upgrade deliberately and re-run `bunx tsc --noEmit`.

New environment variables only reach the OpenCode background **service** after a
restart (`opencode service restart`). Restarting from inside an agent session
kills that session — stage the exports in a detached script instead:

```bash
cat > /tmp/opencode/restart-svc.sh <<'EOF'
#!/bin/bash
export HINDSIGHT_MCP_URL="$(grep -oP '(?<=HINDSIGHT_MCP_URL=")[^"]+' ~/.bash_profile)"
export HINDSIGHT_API_KEY="$(grep -oP '(?<=HINDSIGHT_API_KEY=")[^"]+' ~/.bash_profile)"
exec opencode service restart
EOF
chmod +x /tmp/opencode/restart-svc.sh
setsid nohup /tmp/opencode/restart-svc.sh >/dev/null 2>&1 < /dev/null &
```

Keep the canonical values in `~/.bash_profile` (login shells source it, so
user-initiated restarts inherit them). Config *file* edits hot-reload MCP
servers; an mtime-only `touch` does not.

## 8. Run the pipeline (lab mode, no LLM credentials needed)

```bash
# Phase 2+3 only: deterministic, offline, schema-validated artifacts
.venv/bin/python -m src.pipeline.run_pipeline --plan-only --brief-json lab_brief.json --query "..."
# emits research_brief.json, workflow.yaml, specs/<task_id>/{spec.md,gate_contract.json}
# and red-phase gate suites under tests/gates/
```

Full dispatch (Phase 4, needs the sandbox image, and LLM credentials for the
implement phase — tracked in issue #43):

```bash
.venv/bin/python -m src.pipeline.run_pipeline --query "<research problem>" [--max-retries 3] [--open-pr]
```

## 9. Local verification checklist

```bash
podman info --format '{{.Host.Security.Rootless}}'                                    # true
bash scripts/gates/verify_task.sh task-01-solver && echo "gates: OK"                 # exit 0
.venv/bin/python -m pytest tests/ -q                                                  # green
./scripts/sandbox/run_worktree_sandbox.sh task-01-solver ../worktrees/task-01-solver verify  # exit 0, offline
opencode mcp list                                                                     # browse, github, hindsight, podman-proxy → connected
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:30888/mcp/sci-pipeline/     # 200 (Hindsight MCP)
```

## 10. Gotchas seen on a real machine

- **SELinux**: `podman kube play` needs `chcon -R -t container_file_t -l s0` on
  hostPath volumes; the scripted path (`run_worktree_sandbox.sh`) mounts with `:Z`
  and needs nothing extra.
- **`pyyaml`** must be in the sandbox image or `mypy src/` fails inside the container.
- **Node 22 + npm now installed** (2026-11-28, `/usr/bin/node`) — `bun` remains
  the TypeScript/MCP runtime (`bunx tsc`, `bun test`); the GitHub MCP needs
  neither.
- **Not a git repo / no `origin` / missing commit identity** → dispatch fails fast
  with `DispatchPreconditionError` (by design; set them up first).
- **`DOCKER_HOST`** is preset to a `podman-machine` socket on some setups; the real
  rootless socket is `unix://$XDG_RUNTIME_DIR/podman/podman.sock`.
- **Red-phase gate PRs** are intentionally red; see `docs/04_Deterministic_Gates_and_Test_Harness.md`
  §5 for the amendment procedure before touching `tests/gates/**` or `specs/**`.
- **`{env:NAME}`, not `${env:NAME}`**: the V1 form is silently unsubstituted in
  V2 config — remote URLs surface as `Invalid MCP server URL: $` and env values
  pass through as literal strings. Symptom: a server shows "connected" but every
  authenticated call fails.
- **Concurrent config edits**: an unsaved editor buffer reverted a config
  migration once (the MCP briefly served the archived package again). Reload
  the config file you edited (project `opencode.json` or global `~/.config/opencode/opencode.json`)
  before saving. Also note `opencode mcp list`
  reports the *last attempt's* cached state — a failed server is not retried
  until a config edit or reconnect triggers one.
- **Hindsight `latest` requires an LLM** (`HINDSIGHT_API_LLM_API_KEY` at startup)
  and serves MCP **per bank** at `/mcp/{bank_id}/` — a bank-less URL 404s. Its
  API key is not enforced on `latest`; loopback-only binding (`127.0.0.1`) is
  the current mitigation.
- **Fine-grained PATs** cannot access Projects v2 boards owned by a user account
  — use a classic PAT with `project` scope for the GitHub MCP.
- **NVIDIA driver update ≠ loaded module**: after a `dnf` driver upgrade the
  kernel keeps the old module until reload/reboot, and `nvidia-smi` fails with
  `Driver/library version mismatch`. While mismatched, `nvidia-ctk cdi generate`
  also fails (it needs NVML), so **GPU-in-container setup blocks on the host
  fix**. With the GPU idle, reload in place: `sudo rmmod nvidia_drm
  nvidia_modeset nvidia && sudo modprobe nvidia nvidia_uvm nvidia_modeset
  nvidia_drm` (or reboot). Regenerate the CDI spec afterwards — the spec
  references the versioned driver libraries and must be refreshed on every
  driver update.

## 11. Name-based reverse proxy for podman services (podman-proxy MCP) — *verified 2026-11-28*

> **Since 2026-11-30 the server lives in its own repository**, sibling to this
> one: `../podman-proxy` (own tests, own CI, own docs — extracted from the former
> `mcp/podman-proxy/` directory here). The host-side MCP registration is global
> and points at that repo; nothing about it is tracked in this repo.

Name-based routing to rootless podman services:
`https://<name>.home.arpa` → `/etc/hosts` (name resolution) → `127.0.0.1:443` →
caddy (Host-header routing) → podman container. Managed through MCP tools
(`proxy_add/update/remove/status`, `hosts_*`, `containers_list`; every mutator has
`dry_run`, every change is journaled to `~/.local/state/sci-proxy/journal.jsonl`).
Design + security model: [`../podman-proxy/README.md`](../podman-proxy/README.md)
(issue #45, PR #46).

Correct install sequence (exactly what was executed and verified on this host):

```bash
# 0. prerequisites (verify before starting)
podman info --format '{{.Host.Security.Rootless}}'   # → true
sysctl net.ipv4.ip_unprivileged_port_start           # → ≤ 80, so rootless caddy binds 80/443 (no sysctl change needed here)
bun --version                                        # MCP runtime; no Node/npm on this host
ls ~/.config/containers/systemd/caddy.container      # pre-existing caddy quadlet is reused, not replaced

# 1. phase 1 — user-level: sites/ layout + Caddyfile import + caddy image + quadlet start
cd ../podman-proxy && bash scripts/install.sh

# 2. phase 2 — one-time privileged step (prompts for password): hosts helper + sudoers drop-in
bash scripts/install.sh --sudo

# 3. MCP registration — already in the global config
#    (~/.config/opencode/opencode.json, V2 mcp.servers, protocol "legacy",
#     absolute script path); opencode hot-reloads it
opencode mcp list                                    # → podman-proxy: connected

# 4. verification
sudo -n /usr/local/lib/sci-proxy/hosts-helper list   # → managed hosts block (empty is fine)
curl -sk --resolve demo.home.arpa:443:127.0.0.1 https://demo.home.arpa/   # caddy answers (TLS + routing live)
```

Adding a service (agent tool call, or its manual equivalent):

```
proxy_add  { hostname: "myapp", target: "myapp-container:8080" }
# → sites/myapp.home.arpa.caddy (tls internal) + hosts entry + caddy validate/reload + curl probe
# target forms: "container", "container:port", "host:publishedPort"; remove with proxy_remove
```

Gotchas that shaped the implementation — each was hit live and fixed:

- **Quadlet units are systemd generators.** `systemctl --user enable caddy.service`
  fails with *"transient or generated"*. Use `daemon-reload` + `start`; boot
  enablement comes from the `[Install]` section inside the `.container` file.
- **The caddy container must see `sites/`.** The original quadlet mounted only the
  Caddyfile, so `import sites/*.caddy` matched nothing *inside the container* —
  caddy logged `config is unchanged` on reload and never issued certificates while
  validation kept passing. Fix (install.sh, idempotent): mount
  `Volume=%h/containers/caddy/sites:/etc/caddy/sites:Z` and keep a comments-only
  `sites/000-placeholder.caddy` so the glob always matches.
- **Pasta networking (podman 6 default) changes upstream math.**
  `NetworkSettings.Networks` is `null` for pasta containers; membership must be
  read from `podman network inspect <net>` (`.Containers`). A default-network
  (pasta) container is reachable only via its **published host port** through
  `host.containers.internal` (`169.254.1.2`); container-DNS upstreams
  (`app1-container:8080` style) require a **shared user-defined network** — the
  MCP runs `podman network connect` automatically when needed.
- **`systemctl disable` does not remove a quadlet container** — the generator
  recreates it on next reload/boot. Full removal: stop, `podman rm`, move the
  `.container` file aside, `daemon-reload` (done for `searxng` on 2026-11-28;
  unit preserved as `searxng.container.removed`).
- **Hand-rolled MCP stdio servers** (if you add more): register with
  `protocol: "legacy"`, answer unknown requests with JSON-RPC `-32601` so
  capability probes fail fast, and drain in-flight tool calls on stdin EOF before
  exiting — otherwise piped sessions lose responses.

Trusting the internal CA + proxying MCP URLs (optional, verified 2026-11-28):

```bash
# export caddy's internal root once, trust it system-wide (curl/OpenSSL/browsers)
podman cp caddy:/data/caddy/pki/authorities/local/root.crt ~/containers/caddy/rootCA.crt
sudo cp ~/containers/caddy/rootCA.crt /etc/pki/ca-trust/source/anchors/sci-proxy-root.crt
sudo update-ca-trust
# node/bun-based clients (MCP): append the CA without touching the system store
export NODE_EXTRA_CA_CERTS="$HOME/containers/caddy/rootCA.crt"
# then bank-scoped MCP URLs work through the proxy, e.g.
export HINDSIGHT_MCP_URL="https://hindsight-api.home.arpa/mcp/sci-pipeline/"
```

Pod services behind the proxy: containers in a pod register DNS under the
**pod's** name; a pasta-mode pod (default network) is unreachable from caddy —
recreate it attached to a shared network (e.g. `--network web_net`, named
volumes preserve state) and route `<pod>:<port>`.

Uninstall: `cd ../podman-proxy && bash scripts/install.sh --uninstall` (removes the
sudoers rule + helper; sites and hosts entries persist; caddy is left running as
shared infrastructure).
## 12. Memorilla compression service (optional compressor, issue #49) — CPU build, **disabled by default**

[Memorilla](https://github.com/snap-stanford/memorilla) (Stanford SNAP,
arXiv:2610.21375, Apache-2.0) compresses an entire document collection into a
fixed budget of query-dependent memory tokens for a frozen LLM. It is an
**optional** input to prompt-bound phases: the pipeline is fully functional
without it, and it is **disabled by default** (service off, no MCP entry in
`~/.config/opencode/opencode.json`, `MEMORILLA_URL` unset → research synthesis uses the normal LLM
path). Enable/disable steps are in [`docs/07`](07_Memorilla_Integration.md) §8;
the commands below show how to turn it on when you want it. It ships **no
HTTP or MCP server**, so this repo adds a thin wrapper
(`container/memorilla-service/`) that exposes REST for the pipeline
(`src/pipeline/memorilla.py`) and **MCP tools for agent sessions**. Design and
verified/unverified claims: [`docs/07_Memorilla_Integration.md`](07_Memorilla_Integration.md).

**CPU by decision** (2026-11-29): the 12 GB GPU cannot hold Qwen3-8B bf16 plus
the encoder, so the image installs upstream *without* vLLM and the service runs
its CPU adapter (upstream `MemoryModule` + `MemoryLLM`/transformers + a CPU
encoder). First run downloads ~25 GB into the `memorilla-models` volume.

```bash
# build (from repo root) and run via Quadlet (web_net, 127.0.0.1:8899)
podman build -t localhost/memorilla-service:latest -f container/Containerfile.memorilla .
systemctl --user daemon-reload && systemctl --user start memorilla.service
curl -s http://127.0.0.1:8899/health                       # status + backend
curl -s -X POST http://127.0.0.1:8898/mcp \                   # MCP handshake
  -H 'content-type: application/json' -H 'accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"probe","version":"0.1"}}}'
```

MCP tools (same capabilities as the REST surface): `memorilla_compress`,
`memorilla_answer`, `memorilla_health`. Register in `~/.config/opencode/opencode.json`
(already done when enabled, env-driven like the Hindsight server):

```bash
export MEMORILLA_MCP_URL="http://127.0.0.1:8898/mcp"     # separate MCP port; no trailing slash
export MEMORILLA_API_KEY=""                              # optional, loopback-only
# new env vars only reach the OpenCode service after a restart (Part 7)
```

Pipeline side (`MEMORILLA_URL`, `MEMORILLA_MAX_TOKENS`, `MEMORILLA_TIMEOUT`):
when `MEMORILLA_URL` is set, Phase 2 research synthesis uses
`research_node.memorilla_synthesizer` instead of the OpenAI-compatible LLM
endpoint — with the same payload contract, and fail-closed (an unreachable or
non-JSON response raises `SynthesisError` instead of degrading the brief).

**Measured latency (2026-11-29):** 73.5 s for a 3-document `/v1/compress` call
(16 memory tokens) including the model reload — fine for one research call per
run, not for interactive use. The service is also published through the caddy
proxy (`https://memorilla-api.home.arpa/mcp`, added via the podman-proxy MCP), and
the MCP transport allowlists that host plus loopback. `/health` reports `degraded` with the reason when the model
cannot load, and every call then fails explicitly rather than returning an empty
answer. Measured outcomes belong on the issue (#49).
