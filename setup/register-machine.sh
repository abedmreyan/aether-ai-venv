#!/bin/bash
# register-machine.sh — Register this machine with the Central Registry
# Usage: ./register-machine.sh <machine_id> <machine_ip> [registry_url] [api_key]

MACHINE_ID="${1:-$(hostname)}"
MACHINE_IP="${2:-$(hostname -I | awk '{print $1}')}"
REGISTRY_URL="${3:-${REGISTRY_URL:-http://localhost:8000}}"
API_KEY="${4:-${GATEWAY_API_KEY:-aether-dev-key}}"

echo "Registering machine: $MACHINE_ID @ $MACHINE_IP"

curl -s -X POST "$REGISTRY_URL/machines" \
  -H "X-API-Key: $API_KEY" \
  -H "Content-Type: application/json" \
  -d "{\"id\": \"$MACHINE_ID\", \"address\": \"http://$MACHINE_IP:7800\"}" \
  | python3 -m json.tool

echo ""
echo "✅ Registration request sent."
