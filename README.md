# Aether AI V-Env

> **Platform-agnostic, distributed AI agent infrastructure.**  
> Turn any set of machines into persistent, isolated workstations for your AI agents — with built-in scheduling, hosting, and zero coupling to any specific orchestrator.

---

## Architecture

```
 Any AI System (JARVIS / Aether / Future)
          │  X-API-Key
          ▼
 ┌─────────────────────┐
 │   Gateway  :8000    │  ← Only public port
 └──┬──────┬──────┬───┘
    │      │      │
 Registry Sched Hosting
 :7700   :7600  :7500
    │
 Node Agent :7800 (per machine)
    │
 Agent Containers (Docker, persistent volumes)
```

---

## Modules

| # | Module | Port | What it does |
|---|--------|------|-------------|
| 1 | **Agent Runtime** | 8000 (internal) | Runs *inside* agent containers — shell, browser, vault, files |
| 2 | **Node Agent** | 7800 | Per-machine Docker manager + proxy |
| 3 | **Registry** | 7700 | Agent & machine directory |
| 4 | **Scheduler** | 7600 | DAG task allocation |
| 5 | **Hosting Manager** | 7500 | Deploy apps with auto-HTTPS |
| 6 | **Gateway** | 8000 | Auth, rate limiting, routing |
| 7 | **Setup** | — | Machine setup guide + scripts |

All modules are standalone — use any subset. No vendor lock-in.

---

## Quick Start

### 1. Central Server

```bash
# Clone
git clone <repo> aether-venv && cd aether-venv

# Configure
cp .env.example .env
nano .env    # Set GATEWAY_SECRET, GATEWAY_API_KEYS

# Build agent runtime image (required by Node Agents)
docker build -t aether-agent-runtime:latest ./agent-runtime

# Launch all central services
docker compose up -d

# Verify
curl http://localhost:8000/health
```

### 2. Add More Machines

```bash
# On each additional machine:
sudo bash setup/setup-node.sh           # Install Docker, Caddy, create dirs
MACHINE_ID=machine-02 \
REGISTRY_URL=http://<registry-ip>:8000 \
MACHINE_IP=<this-machine-ip> \
docker compose -f docker-compose.node.yml up -d
./setup/register-machine.sh machine-02 <this-machine-ip>
```

### 3. Create an Agent (from your orchestrator)

```bash
# Create agent (auto-assigns to best machine)
curl -X POST http://<gateway>:8000/agents \
  -H "X-API-Key: your-key" \
  -d '{"agent_id": "researcher-01"}'

# Run a command inside the agent
curl -X POST http://<gateway>:8000/agents/researcher-01/call/exec \
  -H "X-API-Key: your-key" \
  -d '{"cmd": "python3 script.py"}'

# Navigate browser
curl -X POST http://<gateway>:8000/agents/researcher-01/call/browser/navigate \
  -H "X-API-Key: your-key" \
  -d '{"url": "https://example.com"}'

# Store a credential
curl -X POST http://<gateway>:8000/agents/researcher-01/call/vault/store \
  -H "X-API-Key: your-key" \
  -d '{"key": "twitter_token", "value": "abc123"}'
```

### 4. Submit a Task DAG

```bash
curl -X POST http://<gateway>:8000/tasks/dag \
  -H "X-API-Key: your-key" \
  -H "Content-Type: application/json" \
  -d '{
    "tasks": [
      {"id": "scrape",  "cmd": "python3 scrape.py",  "deps": [],         "priority": 7},
      {"id": "analyze", "cmd": "python3 analyze.py", "deps": ["scrape"], "priority": 6},
      {"id": "report",  "cmd": "python3 report.py",  "deps": ["analyze"],"priority": 5}
    ]
  }'
```

### 5. Deploy a Site

```bash
curl -X POST http://<gateway>:8000/sites \
  -H "X-API-Key: your-key" \
  -d '{"site_id": "my-app", "image": "nginx:latest", "domain": "myapp.yourdomain.com"}'
```

---

## Environment Variables

| Variable | Default | Description |
|---|---|---|
| `GATEWAY_SECRET` | `change-me` | JWT signing secret |
| `GATEWAY_API_KEYS` | `jarvis:aether-dev-key` | `name:key` pairs, comma-separated |
| `RATE_LIMIT` | `200/minute` | Per-API-key rate limit |
| `MACHINE_ID` | `local` | Unique ID for this node |
| `REGISTRY_URL` | `http://registry:7700` | Internal registry address |

---

## Project Structure

```
Aether AI V-Env/
├── agent-runtime/      # Module 1: Container runtime API
├── node-agent/         # Module 2: Per-machine manager
├── registry/           # Module 3: Agent & machine registry
├── scheduler/          # Module 4: DAG task scheduler
├── hosting/            # Module 5: App deployment + Caddy
├── gateway/            # Module 6: Auth, routing, rate limiting
├── setup/              # Module 7: Machine setup guide + scripts
│   ├── MACHINE_SETUP_GUIDE.md
│   ├── setup-node.sh
│   ├── register-machine.sh
│   └── health-check.sh
├── docker-compose.yml       # Central server
├── docker-compose.node.yml  # Additional machines
└── README.md
```

---

## Agent Resources (per agent)

| Volume | Mount | Contains |
|---|---|---|
| `agent-{id}-workspace` | `/workspace` | Files, code, projects |
| `agent-{id}-browser` | `/browser-profile` | Chrome profile, cookies, sessions |
| `agent-{id}-vault` | `/vault` | Encrypted credentials (AES-256-GCM) |
| `agent-{id}-logs` | `/logs` | Activity logs |

All volumes persist across container restarts and redeployments.
