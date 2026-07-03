"""
main.py — Node Agent API
Runs on each physical machine. Manages Docker containers for agent environments
and proxies requests from the Central Registry to the correct agent container.
"""
import asyncio
import logging
import os
from typing import Optional

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

import docker_manager as dm
import health as hw

MACHINE_ID = os.environ.get("MACHINE_ID", "unnamed-machine")
REGISTRY_URL = os.environ.get("REGISTRY_URL", "http://registry:7700")

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("node-agent")

app = FastAPI(
    title="Aether Node Agent",
    description="Per-machine API: manages agent containers and proxies runtime calls.",
    version="1.0.0",
)


# ─────────────────────────────────────────────
# Models
# ─────────────────────────────────────────────

class CreateAgentRequest(BaseModel):
    agent_id: str
    vault_key: str
    port: Optional[int] = None


class AgentIdRequest(BaseModel):
    agent_id: str


class SnapshotRequest(BaseModel):
    agent_id: str
    tag: Optional[str] = None


# ─────────────────────────────────────────────
# Startup
# ─────────────────────────────────────────────

HEARTBEAT_INTERVAL = int(os.environ.get("HEARTBEAT_INTERVAL", "30"))  # seconds


async def _register_once() -> bool:
    """Try to register with the central registry. Returns True on success."""
    try:
        host = os.environ.get("NODE_PUBLIC_URL", f"http://{MACHINE_ID}:7800")
        score = hw.capacity_score()
        async with httpx.AsyncClient(timeout=5) as client:
            await client.post(f"{REGISTRY_URL}/machines", json={
                "id": MACHINE_ID,
                "address": host,
                "tags": os.environ.get("NODE_TAGS", ""),
                "capacity_score": score,
            })
        return True
    except Exception:
        return False


async def _heartbeat_loop():
    """
    Background task: retry registration until the registry accepts it,
    then keep sending capacity updates every HEARTBEAT_INTERVAL seconds.
    """
    # Phase 1 — retry until registry is ready (max 60 attempts × 5 s = 5 min)
    for attempt in range(60):
        if await _register_once():
            logger.info(f"[heartbeat] Registered with registry as '{MACHINE_ID}'")
            break
        wait = min(5 * (attempt + 1), 30)   # back-off: 5s → 10s → … → 30s cap
        logger.warning(f"[heartbeat] Registry not ready, retrying in {wait}s (attempt {attempt+1})")
        await asyncio.sleep(wait)
    else:
        logger.error("[heartbeat] Could not reach registry after 60 attempts. Giving up.")
        return

    # Phase 2 — periodic heartbeat: re-register with fresh capacity score
    while True:
        await asyncio.sleep(HEARTBEAT_INTERVAL)
        try:
            host = os.environ.get("NODE_PUBLIC_URL", f"http://{MACHINE_ID}:7800")
            score = hw.capacity_score()
            async with httpx.AsyncClient(timeout=5) as client:
                await client.post(f"{REGISTRY_URL}/machines", json={
                    "id": MACHINE_ID,
                    "address": host,
                    "tags": os.environ.get("NODE_TAGS", ""),
                    "capacity_score": score,
                })
            logger.debug(f"[heartbeat] capacity_score={score}")
        except Exception as e:
            logger.warning(f"[heartbeat] Failed to update registry: {e}")


@app.on_event("startup")
async def startup():
    dm.ensure_network()
    asyncio.create_task(_heartbeat_loop())


# ─────────────────────────────────────────────
# Health
# ─────────────────────────────────────────────

@app.get("/", tags=["health"])
async def root():
    return {"machine_id": MACHINE_ID, "status": "ok"}


@app.get("/health", tags=["health"])
async def get_health():
    info = hw.get_health()
    info["machine_id"] = MACHINE_ID
    info["capacity_score"] = hw.capacity_score()
    return info


# ─────────────────────────────────────────────
# Container Lifecycle
# ─────────────────────────────────────────────

@app.get("/containers", tags=["containers"])
async def list_containers():
    return {"containers": dm.list_containers()}


@app.post("/containers/create", tags=["containers"])
async def create_agent(req: CreateAgentRequest):
    try:
        return dm.create_agent(req.agent_id, req.vault_key, req.port)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/containers/{agent_id}/start", tags=["containers"])
async def start_agent(agent_id: str):
    return dm.start_agent(agent_id)


@app.post("/containers/{agent_id}/stop", tags=["containers"])
async def stop_agent(agent_id: str):
    return dm.stop_agent(agent_id)


@app.post("/containers/{agent_id}/restart", tags=["containers"])
async def restart_agent(agent_id: str):
    return dm.restart_agent(agent_id)


@app.delete("/containers/{agent_id}", tags=["containers"])
async def remove_agent(agent_id: str, volumes: bool = False):
    return dm.remove_agent(agent_id, remove_volumes=volumes)


@app.post("/containers/{agent_id}/snapshot", tags=["containers"])
async def snapshot_agent(agent_id: str, req: SnapshotRequest):
    return dm.snapshot_agent(agent_id, req.tag)


# ─────────────────────────────────────────────
# Proxy to Agent Runtime
# ─────────────────────────────────────────────

@app.api_route(
    "/containers/{agent_id}/proxy/{path:path}",
    methods=["GET", "POST", "PUT", "DELETE", "PATCH"],
    tags=["proxy"],
)
async def proxy_to_agent(agent_id: str, path: str, request: Request):
    """
    Forward any request to the agent's runtime API.
    Resolves the agent container by name on the aether-net Docker network.
    """
    container_host = f"agent-{agent_id}"
    target_url = f"http://{container_host}:8000/{path}"

    body = await request.body()
    headers = dict(request.headers)
    headers.pop("host", None)

    try:
        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.request(
                method=request.method,
                url=target_url,
                content=body,
                headers=headers,
                params=dict(request.query_params),
            )
        return StreamingResponse(
            content=iter([resp.content]),
            status_code=resp.status_code,
            media_type=resp.headers.get("content-type", "application/json"),
        )
    except httpx.ConnectError:
        raise HTTPException(status_code=503, detail=f"Agent {agent_id} is unreachable")
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
