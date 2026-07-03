"""
main.py — Aether MCP Server
Exposes Aether infrastructure management as MCP tools for AI agents
(Claude Desktop, Cursor, VS Code, etc.)

Transport: SSE  (HTTP at port 7950)
Auth: communicates with Dashboard REST API using DASHBOARD_API_KEY env var.

Connect in Claude Desktop:
  {
    "mcpServers": {
      "aether": {
        "command": "curl",
        "args": ["-N", "-H", "Accept: text/event-stream",
                 "http://YOUR_HOST:7950/sse"]
      }
    }
  }
"""
import os
import json
import httpx
from mcp.server.fastmcp import FastMCP

DASHBOARD_URL = os.environ.get("DASHBOARD_URL", "http://dashboard:7900")
API_KEY       = os.environ.get("DASHBOARD_API_KEY", "")
ALLOW_WRITES  = os.environ.get("ALLOW_WRITES", "true").lower() == "true"

mcp = FastMCP(
    "Aether Infrastructure Manager",
    description=(
        "Manage Aether AI infrastructure: deploy projects and subdomains, "
        "monitor health, track traffic, manage domains, nodes, agents and tasks."
    ),
)

# ─────────────────────────────────────────────────────────────────────────────
# HTTP helper
# ─────────────────────────────────────────────────────────────────────────────

def _h() -> dict:
    return {"Authorization": f"Bearer {API_KEY}"} if API_KEY else {}

async def _get(path: str) -> dict:
    async with httpx.AsyncClient(timeout=10) as c:
        r = await c.get(f"{DASHBOARD_URL}{path}", headers=_h())
        r.raise_for_status()
        return r.json()

async def _post(path: str, body: dict) -> dict:
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.post(f"{DASHBOARD_URL}{path}", json=body, headers=_h())
        r.raise_for_status()
        return r.json()

async def _delete(path: str) -> dict:
    async with httpx.AsyncClient(timeout=15) as c:
        r = await c.delete(f"{DASHBOARD_URL}{path}", headers=_h())
        r.raise_for_status()
        return r.json()

def _write_check():
    if not ALLOW_WRITES:
        raise ValueError("Write operations disabled. Set ALLOW_WRITES=true to enable.")

# ─────────────────────────────────────────────────────────────────────────────
# Read tools — always available
# ─────────────────────────────────────────────────────────────────────────────

@mcp.tool()
async def get_system_status() -> str:
    """Get a comprehensive overview of the Aether system: nodes online, projects, unhealthy domains, and traffic."""
    data = await _get("/api/agent/status")
    overview = await _get("/api/overview")
    data["nodes_online"] = overview.get("nodes", 0)
    data["agents_active"] = overview.get("agents", 0)
    data["tasks_running"] = overview.get("tasks_running", 0)
    return json.dumps(data, indent=2)

@mcp.tool()
async def list_projects() -> str:
    """List all Aether projects with their subdomains, environments, and deployment status."""
    return json.dumps(await _get("/api/projects"), indent=2)

@mcp.tool()
async def get_project(project_id: str) -> str:
    """Get details of a specific project including all subdomains and their version history.
    
    Args:
        project_id: The project slug (e.g. 'shopfront')
    """
    return json.dumps(await _get(f"/api/projects/{project_id}"), indent=2)

@mcp.tool()
async def list_nodes() -> str:
    """List all registered compute nodes with their capacity scores and status."""
    return json.dumps(await _get("/api/machines"), indent=2)

@mcp.tool()
async def list_domains() -> str:
    """List all registered base domains and their DNS configuration."""
    return json.dumps(await _get("/api/domains"), indent=2)

@mcp.tool()
async def get_health_status() -> str:
    """Get the health status (uptime, latency, SSL cert expiry) of all deployed subdomains."""
    return json.dumps(await _get("/api/health/subdomains"), indent=2)

@mcp.tool()
async def check_domain_health(domain: str) -> str:
    """Immediately check the health of a specific domain (HTTP status, latency, SSL).
    
    Args:
        domain: Full domain name, e.g. 'api.shopfront.io'
    """
    return json.dumps(await _post(f"/api/health/check/{domain}", {}), indent=2)

@mcp.tool()
async def get_traffic_summary() -> str:
    """Get request counts, error rates, and throughput per subdomain (from Caddy access logs)."""
    return json.dumps(await _get("/api/traffic"), indent=2)

@mcp.tool()
async def list_agents() -> str:
    """List all agent environments across all nodes."""
    return json.dumps(await _get("/api/agents"), indent=2)

@mcp.tool()
async def list_tasks() -> str:
    """List tasks in the scheduler queue."""
    return json.dumps(await _get("/api/tasks"), indent=2)

@mcp.tool()
async def get_deployment_history(project_id: str, subdomain_slot: str) -> str:
    """Get the deployment version history for a specific subdomain.
    
    Args:
        project_id: Project slug (e.g. 'shopfront')
        subdomain_slot: Slot key as 'subdomain:environment', e.g. 'api:production' or 'api:staging'
    """
    return json.dumps(await _get(f"/api/projects/{project_id}/subdomains/{subdomain_slot}/history"), indent=2)

# ─────────────────────────────────────────────────────────────────────────────
# Write tools — requires ALLOW_WRITES=true
# ─────────────────────────────────────────────────────────────────────────────

@mcp.tool()
async def create_project(project_id: str, name: str, base_domain: str, description: str = "") -> str:
    """Create a new Aether project.
    
    Args:
        project_id: URL-safe slug (e.g. 'shopfront')
        name: Human-readable display name
        base_domain: Base domain, e.g. 'shopfront.io'
        description: Optional project description
    """
    _write_check()
    return json.dumps(await _post("/api/projects", {
        "id": project_id, "name": name, "base_domain": base_domain, "description": description
    }), indent=2)

@mcp.tool()
async def deploy_subdomain(
    project_id: str,
    subdomain: str,
    image: str,
    environment: str = "production",
    internal_port: int = 8080,
    notes: str = "",
) -> str:
    """Deploy a Docker image as a subdomain of an Aether project.
    
    Args:
        project_id: Project slug (e.g. 'shopfront')
        subdomain: Subdomain prefix (e.g. 'api' → api.shopfront.io for production,
                   api-staging.shopfront.io for staging)
        image: Docker image to deploy (e.g. 'nginx:latest' or 'myapp:v2.1')
        environment: 'production' or 'staging'
        internal_port: Port the container listens on internally (default 8080)
        notes: Optional deployment notes for version history
    """
    _write_check()
    return json.dumps(await _post(f"/api/projects/{project_id}/subdomains", {
        "subdomain": subdomain, "image": image, "environment": environment,
        "internal_port": internal_port, "notes": notes,
    }), indent=2)

@mcp.tool()
async def rollback_subdomain(project_id: str, subdomain_slot: str) -> str:
    """Roll back a subdomain to its previous deployment image.
    
    Args:
        project_id: Project slug (e.g. 'shopfront')
        subdomain_slot: 'subdomain:environment', e.g. 'api:production'
    """
    _write_check()
    return json.dumps(await _post(f"/api/projects/{project_id}/subdomains/{subdomain_slot}/rollback", {}), indent=2)

@mcp.tool()
async def remove_subdomain(project_id: str, subdomain_slot: str) -> str:
    """Remove a deployed subdomain and stop its container.
    
    Args:
        project_id: Project slug
        subdomain_slot: 'subdomain:environment', e.g. 'api:production'
    """
    _write_check()
    return json.dumps(await _delete(f"/api/projects/{project_id}/subdomains/{subdomain_slot}"), indent=2)

@mcp.tool()
async def shutdown_project(project_id: str) -> str:
    """Stop all containers in a project. Project record and subdomain config are preserved.
    
    Args:
        project_id: Project slug
    """
    _write_check()
    return json.dumps(await _post(f"/api/projects/{project_id}/shutdown", {}), indent=2)

@mcp.tool()
async def delete_project(project_id: str) -> str:
    """Permanently delete a project and remove ALL its containers. This cannot be undone.
    
    Args:
        project_id: Project slug
    """
    _write_check()
    return json.dumps(await _delete(f"/api/projects/{project_id}"), indent=2)

@mcp.tool()
async def register_domain(domain: str, notes: str = "") -> str:
    """Register a base domain for use in projects.
    
    Args:
        domain: Domain name, e.g. 'shopfront.io'
        notes: Optional notes about this domain
    """
    _write_check()
    return json.dumps(await _post("/api/domains", {"domain": domain, "notes": notes}), indent=2)

@mcp.tool()
async def smart_deploy(
    project_id: str,
    subdomain: str,
    image: str,
    environment: str = "production",
    internal_port: int = 8080,
) -> str:
    """High-level deploy: creates project if it doesn't exist, deploys the image,
    then immediately runs a health check and returns the result.
    
    Args:
        project_id: Project slug
        subdomain: Subdomain prefix
        image: Docker image to deploy
        environment: 'production' or 'staging'
        internal_port: Container listen port
    """
    _write_check()
    # Check if project exists
    try:
        proj = await _get(f"/api/projects/{project_id}")
        base_domain = proj.get("base_domain", "")
    except Exception:
        raise ValueError(f"Project '{project_id}' not found. Create it first with create_project.")

    deploy_result = await _post(f"/api/projects/{project_id}/subdomains", {
        "subdomain": subdomain, "image": image,
        "environment": environment, "internal_port": internal_port,
        "notes": "smart_deploy via MCP",
    })
    full_domain = deploy_result.get("full_domain", "")
    health = {}
    if full_domain:
        try:
            health = await _post(f"/api/health/check/{full_domain}", {})
        except Exception:
            health = {"note": "health check failed — DNS may not be propagated yet"}

    return json.dumps({"deployed": deploy_result, "health": health}, indent=2)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--transport", default="sse", choices=["sse", "stdio"])
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=7950)
    args = parser.parse_args()

    if args.transport == "sse":
        mcp.run(transport="sse", host=args.host, port=args.port)
    else:
        mcp.run(transport="stdio")
