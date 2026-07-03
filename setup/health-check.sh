#!/bin/bash
# health-check.sh — Verify this node is ready
echo "=== Aether Node Health Check ==="

echo ""
echo "[ Docker ]"
docker version --format "  version: {{.Server.Version}}" 2>/dev/null || echo "  ❌ Docker not running"
docker network inspect aether-net > /dev/null 2>&1 && echo "  ✅ aether-net present" || echo "  ⚠️  aether-net missing (run setup-node.sh)"

echo ""
echo "[ Node Agent ]"
curl -s http://localhost:7800/health | python3 -m json.tool 2>/dev/null \
  || echo "  ❌ Node Agent not responding on :7800"

echo ""
echo "[ Caddy ]"
curl -s http://localhost:2019/config/ > /dev/null && echo "  ✅ Caddy API responding" \
  || echo "  ⚠️  Caddy API not responding on :2019"

echo ""
echo "[ Disk & Memory ]"
df -h / | tail -1 | awk '{print "  Disk: "$4" free of "$2}'
free -h | grep Mem | awk '{print "  RAM:  "$7" free of "$2}'
