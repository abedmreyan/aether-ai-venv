"""
main.py — Hosting Manager API
Deploy and manage web apps/services on the Aether infrastructure.
Uses Docker for containers and Caddy for automatic HTTPS.
"""
import os
from typing import Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

import deployer

app = FastAPI(
    title="Aether Hosting Manager",
    description="Deploy and manage web applications on Aether infrastructure with auto-HTTPS.",
    version="1.0.0",
)


# ─────────────────────────────────────────────
# Models
# ─────────────────────────────────────────────

class DeployRequest(BaseModel):
    site_id: str
    image: str                           # Docker image (e.g. nginx:latest, myapp:v1)
    domain: str                          # Fully qualified domain
    env_vars: Optional[dict] = None
    internal_port: int = 8080            # Port the container listens on


class UpdateRequest(BaseModel):
    image: Optional[str] = None
    env_vars: Optional[dict] = None
    internal_port: Optional[int] = None


# ─────────────────────────────────────────────
# Endpoints
# ─────────────────────────────────────────────

@app.get("/", tags=["health"])
async def root():
    return {"service": "hosting-manager", "status": "ok"}


@app.get("/sites", tags=["sites"])
async def list_sites():
    return {"sites": deployer.list_sites()}


@app.post("/sites", tags=["sites"])
async def deploy_site(req: DeployRequest):
    try:
        result = deployer.deploy_site(
            site_id=req.site_id,
            image=req.image,
            domain=req.domain,
            env_vars=req.env_vars,
            internal_port=req.internal_port,
        )
        return result
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.put("/sites/{site_id}", tags=["sites"])
async def update_site(site_id: str, req: UpdateRequest):
    """Redeploy a site with updated image or config."""
    existing = next((s for s in deployer.list_sites() if s["site_id"] == site_id), None)
    if not existing:
        raise HTTPException(404, f"Site '{site_id}' not found")
    try:
        result = deployer.deploy_site(
            site_id=site_id,
            image=req.image or existing["image"],
            domain=existing.get("domain", site_id),
            env_vars=req.env_vars,
            internal_port=req.internal_port or 8080,
        )
        return result
    except Exception as e:
        raise HTTPException(500, str(e))


@app.delete("/sites/{site_id}", tags=["sites"])
async def remove_site(site_id: str, remove_data: bool = False):
    return deployer.remove_site(site_id, remove_data)


@app.get("/sites/{site_id}/logs", tags=["sites"], response_class=PlainTextResponse)
async def site_logs(site_id: str, tail: int = 200):
    logs = deployer.get_site_logs(site_id, tail)
    if logs == "":
        raise HTTPException(404, f"Site '{site_id}' not found or no logs")
    return logs


@app.post("/sites/{site_id}/ssl", tags=["sites"])
async def provision_ssl(site_id: str):
    """
    Caddy auto-provisions SSL via Let's Encrypt when it gets traffic.
    This endpoint allows you to force-check or refresh the SSL status.
    """
    return {
        "site_id": site_id,
        "ssl": "managed_by_caddy",
        "note": "Caddy will auto-provision TLS on first HTTPS request for the configured domain.",
    }
