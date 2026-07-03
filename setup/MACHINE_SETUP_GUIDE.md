# Aether Machine Setup Guide

## Overview

This guide turns any Ubuntu 22.04 machine into a fully operational **Aether V-Env node** — capable of hosting AI agent environments and deploying your web apps/services.

---

## 1. Hardware Recommendations

| Tier | CPU | RAM | Disk | GPU | Use Case |
|------|-----|-----|------|-----|----------|
| Minimal | 4 cores | 8 GB | 100 GB SSD | None | 2–4 agents |
| Standard | 8–12 cores | 32 GB | 500 GB SSD | None | 8–12 agents |
| Power | 16+ cores | 64 GB | 1 TB NVMe | NVIDIA RTX+ | 20+ agents, GPU tasks |

---

## 2. OS Installation

Install **Ubuntu Server 22.04 LTS** (not Desktop — no GUI overhead).

```bash
# After install: ensure system is up to date
sudo apt update && sudo apt upgrade -y
```

---

## 3. Network Configuration

```bash
# Set a static IP (edit to match your network)
sudo nano /etc/netplan/00-installer-config.yaml
```

```yaml
network:
  version: 2
  ethernets:
    eth0:
      dhcp4: false
      addresses: [192.168.1.XX/24]     # ← your static IP
      gateway4: 192.168.1.1
      nameservers:
        addresses: [1.1.1.1, 8.8.8.8]
```

```bash
sudo netplan apply
```

**Firewall rules:**

```bash
sudo ufw allow 22      # SSH
sudo ufw allow 7800    # Node Agent API (internal only)
sudo ufw allow 80      # HTTP (Caddy)
sudo ufw allow 443     # HTTPS (Caddy)
sudo ufw enable
```

> [!IMPORTANT]
> Port 7800 (Node Agent) should only be accessible from your Central Registry server, not the public internet. Use firewall rules or a VPN.

---

## 4. Docker Installation

```bash
# Install Docker Engine
curl -fsSL https://get.docker.com -o get-docker.sh
sudo sh get-docker.sh

# Add your user to docker group
sudo usermod -aG docker $USER
newgrp docker

# Verify
docker version
```

---

## 5. Caddy (Reverse Proxy + Auto-HTTPS)

```bash
# Install Caddy
sudo apt install -y debian-keyring debian-archive-keyring apt-transport-https
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' \
  | sudo gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' \
  | sudo tee /etc/apt/sources.list.d/caddy-stable.list
sudo apt update && sudo apt install caddy

# Enable Caddy Admin API (required for Hosting Manager)
sudo nano /etc/caddy/Caddyfile
```

Minimal Caddyfile to enable API:
```
{
    admin localhost:2019
}
```

```bash
sudo systemctl enable caddy
sudo systemctl start caddy
```

---

## 6. Deploy Node Agent

```bash
# Clone project
git clone <your-repo-url> /opt/aether-venv
cd /opt/aether-venv

# Copy environment file
cp .env.example .env
nano .env   # Set MACHINE_ID, REGISTRY_URL

# Build and run Node Agent
docker compose -f docker-compose.node.yml up -d node-agent
```

**docker-compose.node.yml** (per-machine, minimal):

```yaml
version: "3.9"
services:
  node-agent:
    build: ./node-agent
    ports:
      - "7800:7800"
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock
      - /data/agents:/data/agents
    environment:
      - MACHINE_ID=${MACHINE_ID}
      - REGISTRY_URL=${REGISTRY_URL}
      - NODE_PUBLIC_URL=http://${MACHINE_IP}:7800
    restart: unless-stopped
    networks:
      - aether-net

networks:
  aether-net:
    driver: bridge
    name: aether-net
```

---

## 7. Register with Central Registry

```bash
# Register this machine
curl -X POST http://<registry-url>/machines \
  -H "X-API-Key: <your-api-key>" \
  -H "Content-Type: application/json" \
  -d '{"id": "machine-01", "address": "http://192.168.1.XX:7800"}'
```

Or use the provided script:

```bash
cd /opt/aether-venv/setup
./register-machine.sh machine-01 192.168.1.XX
```

---

## 8. GPU Passthrough (Optional)

```bash
# Install NVIDIA drivers
sudo apt install nvidia-driver-535 -y
sudo reboot

# Verify
nvidia-smi

# Install NVIDIA Container Toolkit
distribution=$(. /etc/os-release; echo $ID$VERSION_ID)
curl -s -L https://nvidia.github.io/nvidia-docker/gpgkey | sudo apt-key add -
curl -s -L https://nvidia.github.io/nvidia-docker/$distribution/nvidia-docker.list \
  | sudo tee /etc/apt/sources.list.d/nvidia-docker.list
sudo apt update && sudo apt install -y nvidia-container-toolkit
sudo systemctl restart docker
```

Tag this machine as `gpu` when registering so the Scheduler routes GPU tasks to it.

---

## 9. Monitoring (Optional but Recommended)

```bash
# Run Prometheus + Grafana
docker compose -f docker-compose.monitoring.yml up -d
```

Access Grafana at `http://<machine-ip>:3000` (default login: admin/admin).

---

## 10. Security Hardening Checklist

- [ ] Disable SSH password auth — use key-based only (`PasswordAuthentication no` in `/etc/ssh/sshd_config`)
- [ ] Rotate default API keys (`GATEWAY_API_KEYS`, `GATEWAY_SECRET` in `.env`)
- [ ] Keep Node Agent port (7800) behind a VPN or firewall rule
- [ ] Enable automatic security updates: `sudo dpkg-reconfigure unattended-upgrades`
- [ ] Set up log rotation for Docker: configure `max-size` and `max-file` in `/etc/docker/daemon.json`
- [ ] Use strong, unique `VAULT_KEY` per agent (auto-generated by Registry — don't override)
- [ ] Back up `/data/agents` volumes regularly (contains all agent workspaces)

---

## Quick Verification

```bash
# Is Node Agent running?
curl http://localhost:7800/health

# Is it visible to registry?
curl http://<registry-url>/machines

# Create a test agent (from Central Registry)
curl -X POST http://<gateway-url>/agents \
  -H "X-API-Key: <key>" \
  -d '{"agent_id": "test-001", "machine_id": "machine-01"}'

# Check agent is up
curl http://<gateway-url>/agents/test-001 -H "X-API-Key: <key>"
```
