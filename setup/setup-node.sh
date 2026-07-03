#!/bin/bash
# setup-node.sh — One-command setup for an Aether V-Env node (Ubuntu 22.04)
# Usage: sudo bash setup-node.sh

set -e

echo "==============================="
echo "  Aether V-Env Node Setup"
echo "==============================="

# 1. Update system
echo "[1/6] Updating system..."
apt update && apt upgrade -y

# 2. Install Docker
echo "[2/6] Installing Docker..."
curl -fsSL https://get.docker.com -o /tmp/get-docker.sh
sh /tmp/get-docker.sh
usermod -aG docker "$SUDO_USER"

# 3. Install Caddy
echo "[3/6] Installing Caddy..."
apt install -y debian-keyring debian-archive-keyring apt-transport-https curl gnupg
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' \
  | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' \
  | tee /etc/apt/sources.list.d/caddy-stable.list
apt update && apt install -y caddy

# 4. Create data directories
echo "[4/6] Creating data directories..."
mkdir -p /data/agents /data/caddy/sites
chown -R "$SUDO_USER":"$SUDO_USER" /data

# 5. Create shared Docker network
echo "[5/6] Creating aether-net Docker network..."
docker network create aether-net 2>/dev/null || echo "  (already exists)"

# 6. Configure minimal Caddyfile
echo "[6/6] Configuring Caddy..."
cat > /etc/caddy/Caddyfile << 'EOF'
{
    admin localhost:2019
}
EOF
systemctl enable caddy
systemctl restart caddy

echo ""
echo "✅ Node setup complete!"
echo ""
echo "Next steps:"
echo "  1. Set MACHINE_ID and REGISTRY_URL in your .env file"
echo "  2. Run: docker compose -f docker-compose.node.yml up -d"
echo "  3. Register: ./setup/register-machine.sh <machine_id> <ip>"
