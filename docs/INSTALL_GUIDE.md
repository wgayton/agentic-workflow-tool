# Local Lab Installation Guide: Research & Scientific Coding Agentic Pipeline

This guide provides step-by-step instructions to install, configure, and verify the entire agentic research and scientific coding pipeline on a **single local Linux/WSL2 lab machine** centered around **Rootless Podman** and a **local Kubernetes cluster** (k3s or kind).

---

## Architecture Overview (Single-Node Local Lab)

```
┌────────────────────────────────────────────────────────────────────────────┐
│ Local Workstation (Linux / WSL2)                                           │
│                                                                            │
│  ┌────────────────────────────────────┐   ┌─────────────────────────────┐  │
│  │ Host Orchestration & Repo          │   │ Local Kubernetes (k3s/kind) │  │
│  │ - Git Repo + ../worktrees/<task>   │   │ - Hindsight Memory Service  │  │
│  │ - Archon DAG Orchestrator          │   │   (bank_id: sci-pipeline)   │  │
│  │ - LangGraph Research Node          │   │ - CI Gate Runner Jobs       │  │
│  │ - GitHub & Hindsight MCP Servers   │   │ - Podman OCI Image Registry │  │
│  └─────────────────┬──────────────────┘   └──────────────▲──────────────┘  │
│                    │ spawns ephemeral                    │ shares OCI      │
│                    ▼                                     │ Pod YAML        │
│  ┌───────────────────────────────────────────────────────┴──────────────┐  │
│  │ Rootless Podman Task Sandbox (per Git Worktree)                      │  │
│  │ - --userns=keep-id --cap-drop=ALL --read-only                        │  │
│  │ - /workspace/tests/gates & /workspace/specs mounted :ro,Z            │  │
│  │ - OpenCode + gate-guard.ts + pytest / Pandera / Hypothesis / Ruff    │  │
│  └──────────────────────────────────────────────────────────────────────┘  │
└────────────────────────────────────────────────────────────────────────────┘
```

---

## Step 1: Install Host System Prerequisites

Install the foundational CLI tools, rootless container runtime, Python package manager (`uv`), and Node.js 20 LTS.

### 1.1 Fedora / RHEL / Rocky Linux
```bash
sudo dnf install -y   git gh podman podman-compose slirp4netns pasta   python3.11 python3.11-devel jq curl tar

# Install Node.js 20 LTS
curl -fsSL https://rpm.nodesource.com/setup_20.x | sudo bash -
sudo dnf install -y nodejs
```

### 1.2 Ubuntu / Debian / WSL2
```bash
sudo apt-get update && sudo apt-get install -y   git podman uidmap slirp4netns pasta   python3.11 python3.11-venv python3-dev jq curl tar

# Install GitHub CLI (gh)
curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg | sudo dd of=/usr/share/keyrings/githubcli-archive-keyring.gpg
echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" | sudo tee /etc/apt/sources.list.d/github-cli.list > /dev/null
sudo apt-get update && sudo apt-get install -y gh

# Install Node.js 20 LTS
curl -fsSL https://deb.nodesource.com/setup_20.x | sudo -E bash -
sudo apt-get install -y nodejs
```

### 1.3 Install `uv` (Fast Python Environment Manager)
```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
source "$HOME/.local/bin/env"
```

### 1.4 Enable Rootless Podman Socket & Subuid Mapping
```bash
# Verify subuid/subgid ranges exist for your user
grep "^${USER}:" /etc/subuid /etc/subgid || sudo usermod --add-subuids 100000-165535 --add-subgids 100000-165535 "$USER"
podman system migrate

# Enable user-level Podman API socket (needed for local orchestration & MCP)
systemctl --user enable --now podman.socket
export DOCKER_HOST="unix://${XDG_RUNTIME_DIR}/podman/podman.sock"
```

---

## Step 2: Set Up Local Kubernetes (k3s or kind)

Running a lightweight single-node Kubernetes cluster locally lets you host persistent stateful services (**Hindsight**) and run identical `sandbox-pod.yaml` CI verification jobs locally.

### Option A: Single-Node `k3s` (Recommended for Native Linux)
```bash
curl -sfL https://get.k3s.io | INSTALL_K3S_EXEC="--write-kubeconfig-mode 644" sh -
mkdir -p ~/.kube
cp /etc/rancher/k3s/k3s.yaml ~/.kube/config
chmod 600 ~/.kube/config
kubectl get nodes
```

### Option B: `kind` Using Podman Provider (Recommended for WSL2 or Rootless-Only Hosts)
```bash
# Install kubectl and kind
curl -LO "https://dl.k8s.io/release/$(curl -L -s https://dl.k8s.io/release/stable.txt)/bin/linux/amd64/kubectl"
sudo install -o root -g root -m 0755 kubectl /usr/local/bin/kubectl

curl -Lo ./kind https://kind.sigs.k8s.io/dl/latest/kind-linux-amd64
sudo install -o root -g root -m 0755 kind /usr/local/bin/kind

# Create local cluster backed by rootless Podman
KIND_EXPERIMENTAL_PROVIDER=podman kind create cluster --name sci-lab
kubectl cluster-info --context kind-sci-lab
```

---

## Step 3: Configure Secrets in Podman & Kubernetes

Never store raw API keys inside `.env` files mounted into agent sandboxes. Store them once in **Podman Secrets** and **Kubernetes Secrets**.

```bash
# 1. Authenticate GitHub CLI
gh auth login

# 2. Store secrets in Rootless Podman
printf "%s" "$(gh auth token)" | podman secret create github_token -
printf "%s" "<YOUR_ANTHROPIC_OR_OPENAI_KEY>" | podman secret create llm_api_key -
printf "%s" "local-lab-hindsight-key" | podman secret create hindsight_api_key -

# 3. Mirror secrets into local Kubernetes
kubectl create namespace sci-pipeline --dry-run=client -o yaml | kubectl apply -f -
kubectl -n sci-pipeline create secret generic sci-pipeline-secrets   --from-literal=GITHUB_TOKEN="$(gh auth token)"   --from-literal=LLM_API_KEY="<YOUR_ANTHROPIC_OR_OPENAI_KEY>"   --from-literal=HINDSIGHT_API_KEY="local-lab-hindsight-key"   --dry-run=client -o yaml | kubectl apply -f -
```

---

## Step 4: Initialize Repository Structure & Host Python/Node Tooling

Run the automated `bootstrap_local_lab.sh` script (or execute manually) to scaffold the Phase 1 directories, install host orchestration packages, and configure OpenCode.

### 4.1 Directory Scaffolding
```bash
mkdir -p   src/research   src/orchestrator   specs   tests/gates   docs   container   k8s   .opencode/plugins   .github/workflows   scripts/agentic_workflow_tool/repo_bootstrap   scripts/agentic_workflow_tool/sandbox
```

### 4.2 Install Host Python Orchestration & Research Stack (`uv`)
```bash
uv venv .venv --python 3.11
source .venv/bin/activate

uv pip install   langgraph langchain-core pydantic   pytest pytest-timeout pandera hypothesis   ruff mypy httpx pyyaml
```

### 4.3 Install OpenCode & TypeScript Plugin Dependencies
```bash
npm init -y
npm install -D typescript @types/node tsx
npm install -g opencode-ai
```

---

## Step 5: Deploy Hindsight Memory Service & MCP Servers

### 5.1 Deploy Hindsight to Local Kubernetes (`k8s/hindsight.yaml`)
Deploy Hindsight as a stateful service in the `sci-pipeline` namespace so cross-stage memory (`bank_id: sci-pipeline`) persists across ephemeral worktree sandboxes:

```bash
cat <<'EOF' > k8s/hindsight.yaml
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: hindsight-data
  namespace: sci-pipeline
spec:
  accessModes: ["ReadWriteOnce"]
  resources:
    requests:
      storage: 5Gi
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: hindsight-server
  namespace: sci-pipeline
spec:
  replicas: 1
  selector:
    matchLabels:
      app: hindsight
  template:
    metadata:
      labels:
        app: hindsight
    spec:
      containers:
        - name: hindsight
          image: ghcr.io/vectorize-io/hindsight:latest
          ports:
            - containerPort: 8888
          env:
            - name: HINDSIGHT_API_KEY
              valueFrom:
                secretKeyRef:
                  name: sci-pipeline-secrets
                  key: HINDSIGHT_API_KEY
          volumeMounts:
            - name: data
              mountPath: /data
      volumes:
        - name: data
          persistentVolumeClaim:
            claimName: hindsight-data
---
apiVersion: v1
kind: Service
metadata:
  name: hindsight-service
  namespace: sci-pipeline
spec:
  type: NodePort
  selector:
    app: hindsight
  ports:
    - port: 8888
      targetPort: 8888
      nodePort: 30888
EOF

kubectl apply -f k8s/hindsight.yaml
```
*(Hindsight is now reachable on your local host at `http://127.0.0.1:30888`.)*

### 5.2 Configure MCP Servers for OpenCode (`opencode.json`)
Register the **Hindsight MCP** and **GitHub MCP** servers in your project root `opencode.json` so OpenCode and Archon can recall `negative_constraint` logs and update GitHub Issues:

```bash
cat <<'EOF' > opencode.json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "hindsight": {
      "type": "remote",
      "url": "http://127.0.0.1:30888/mcp",
      "headers": {
        "Authorization": "Bearer local-lab-hindsight-key"
      }
    },
    "github": {
      "type": "local",
      "command": ["npx", "-y", "@modelcontextprotocol/server-github"],
      "environment": {
        "GITHUB_PERSONAL_ACCESS_TOKEN": "{env:GITHUB_TOKEN}"
      }
    }
  },
  "plugin": ["./.opencode/plugins/gate-guard.ts"]
}
EOF
```

---

## Step 6: Build & Import the Podman Agent Sandbox Image

Build `localhost/sci-agent-sandbox:latest` from `container/Containerfile.agent` and load it into your local Kubernetes node so both Podman and Kubernetes use the exact same offline-capable image.

```bash
# 1. Build rootless Podman image
podman build -t localhost/sci-agent-sandbox:latest -f container/Containerfile.agent .

# 2. Import into local Kubernetes (choose matching cluster tool):
# If using k3s:
podman save localhost/sci-agent-sandbox:latest | sudo k3s ctr images import -

# If using kind:
podman save localhost/sci-agent-sandbox:latest -o /tmp/sci-agent-sandbox.tar
KIND_EXPERIMENTAL_PROVIDER=podman kind load image-archive /tmp/sci-agent-sandbox.tar --name sci-lab
rm -f /tmp/sci-agent-sandbox.tar
```

---

## Step 7: End-to-End Local Lab Verification Checklist

Run these four checks to confirm your local lab stack is ready for Phase 1–4 execution:

1. **Verify Rootless Podman & Read-Only Gate Mounts:**
   ```bash
   chmod +x scripts/agentic_workflow_tool/sandbox/run_worktree_sandbox.sh
   ./scripts/agentic_workflow_tool/sandbox/run_worktree_sandbox.sh verify .
   ```
2. **Verify Local Kubernetes Cluster & Hindsight Pod:**
   ```bash
   kubectl -n sci-pipeline get pods
   curl -s http://127.0.0.1:30888/health || echo "Check Hindsight container logs"
   ```
3. **Verify Podman Secrets:**
   ```bash
   podman secret ls
   ```
4. **Verify Host Python & OpenCode CLI:**
   ```bash
   source .venv/bin/activate
   python -c "import langgraph, pandera, hypothesis, pydantic; print('Python stack OK')"
   opencode --version
   ```
