"""
main.py — Registry Service API
Central directory of all agents and machines. Orchestrates agent creation
across machines. Any AI system can consume this without knowing the underlying
machine topology.
"""
import base64
import json
import os
from datetime import datetime
from typing import Optional

import httpx
from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel
from sqlmodel import Session, select

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from database import get_session, init_db
from models import Agent, Machine

app = FastAPI(
    title="Aether Registry",
    description="Agent and machine registry for Aether AI V-Env. Orchestrator-agnostic.",
    version="1.0.0",
)


@app.on_event("startup")
def startup():
    init_db()


# ─────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────

def _generate_vault_key() -> str:
    """Generate a fresh AES-256 key, base64 encoded."""
    return base64.b64encode(os.urandom(32)).decode()


async def _call_node(machine_address: str, method: str, path: str, **kwargs) -> dict:
    """Make an HTTP call to a Node Agent."""
    url = f"{machine_address.rstrip('/')}/{path.lstrip('/')}"
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await getattr(client, method)(url, **kwargs)
        resp.raise_for_status()
        return resp.json()


def _pick_machine(session: Session, machine_id: str | None) -> Machine:
    """Pick the best available machine, or return the requested one."""
    if machine_id:
        m = session.get(Machine, machine_id)
        if not m:
            raise HTTPException(404, f"Machine '{machine_id}' not registered")
        return m
    machines = session.exec(select(Machine)).all()
    if not machines:
        raise HTTPException(503, "No machines registered")
    return max(machines, key=lambda m: m.capacity_score)


# ─────────────────────────────────────────────
# Models
# ─────────────────────────────────────────────

class MachineRegisterRequest(BaseModel):
    id: str
    address: str
    tags: Optional[str] = None
    capacity_score: Optional[float] = None


class AgentCreateRequest(BaseModel):
    agent_id: str
    machine_id: Optional[str] = None     # Auto-selects best machine if None
    port: Optional[int] = None


class AgentUpdateRequest(BaseModel):
    status: Optional[str] = None
    metadata: Optional[dict] = None


# ─────────────────────────────────────────────
# Machines
# ─────────────────────────────────────────────

@app.post("/machines", tags=["machines"])
async def register_machine(req: MachineRegisterRequest, session: Session = Depends(get_session)):
    now = datetime.utcnow()
    existing = session.get(Machine, req.id)
    if existing:
        existing.address = req.address
        existing.last_seen = now
        if req.capacity_score is not None:
            existing.capacity_score = req.capacity_score
        if req.tags:
            existing.tags = req.tags
        session.add(existing)
    else:
        machine = Machine(id=req.id, address=req.address, tags=req.tags, last_seen=now)
        session.add(machine)
    session.commit()
    return {"registered": req.id}


@app.get("/machines", tags=["machines"])
async def list_machines(session: Session = Depends(get_session)):
    machines = session.exec(select(Machine)).all()
    return {"machines": [m.model_dump() for m in machines]}


@app.get("/machines/{machine_id}", tags=["machines"])
async def get_machine(machine_id: str, session: Session = Depends(get_session)):
    m = session.get(Machine, machine_id)
    if not m:
        raise HTTPException(404, "Machine not found")
    return m.model_dump()


@app.get("/machines/{machine_id}/capacity", tags=["machines"])
async def machine_capacity(machine_id: str, session: Session = Depends(get_session)):
    m = session.get(Machine, machine_id)
    if not m:
        raise HTTPException(404, "Machine not found")
    try:
        health = await _call_node(m.address, "get", "health")
        m.capacity_score = health.get("capacity_score", m.capacity_score)
        m.last_seen = datetime.utcnow()
        session.add(m)
        session.commit()
        return health
    except Exception as e:
        raise HTTPException(503, f"Cannot reach machine: {e}")


# ─────────────────────────────────────────────
# Agents
# ─────────────────────────────────────────────

@app.post("/agents", tags=["agents"])
async def create_agent(req: AgentCreateRequest, session: Session = Depends(get_session)):
    if session.get(Agent, req.agent_id):
        raise HTTPException(409, f"Agent '{req.agent_id}' already exists")

    machine = _pick_machine(session, req.machine_id)
    vault_key = _generate_vault_key()

    # Ask the Node Agent to spin up the container
    try:
        result = await _call_node(
            machine.address, "post", "containers/create",
            json={"agent_id": req.agent_id, "vault_key": vault_key, "port": req.port},
        )
    except Exception as e:
        raise HTTPException(500, f"Node agent error: {e}")

    agent = Agent(
        id=req.agent_id,
        machine_id=machine.id,
        status="running",
        vault_key_b64=vault_key,
    )
    session.add(agent)
    session.commit()
    return {"agent_id": req.agent_id, "machine_id": machine.id, "container": result}


@app.get("/agents", tags=["agents"])
async def list_agents(
    status: Optional[str] = None,
    machine_id: Optional[str] = None,
    session: Session = Depends(get_session),
):
    query = select(Agent)
    agents = session.exec(query).all()
    if status:
        agents = [a for a in agents if a.status == status]
    if machine_id:
        agents = [a for a in agents if a.machine_id == machine_id]
    return {"agents": [a.model_dump() for a in agents]}


@app.get("/agents/{agent_id}", tags=["agents"])
async def get_agent(agent_id: str, session: Session = Depends(get_session)):
    a = session.get(Agent, agent_id)
    if not a:
        raise HTTPException(404, "Agent not found")
    return a.model_dump()


@app.patch("/agents/{agent_id}", tags=["agents"])
async def update_agent(
    agent_id: str, req: AgentUpdateRequest, session: Session = Depends(get_session)
):
    a = session.get(Agent, agent_id)
    if not a:
        raise HTTPException(404, "Agent not found")
    if req.status:
        a.status = req.status
    if req.metadata:
        a.agent_meta = json.dumps(req.metadata)
    a.last_seen = datetime.utcnow()
    session.add(a)
    session.commit()
    return a.model_dump()


@app.delete("/agents/{agent_id}", tags=["agents"])
async def delete_agent(
    agent_id: str,
    remove_volumes: bool = False,
    session: Session = Depends(get_session),
):
    a = session.get(Agent, agent_id)
    if not a:
        raise HTTPException(404, "Agent not found")
    machine = session.get(Machine, a.machine_id)
    if machine:
        try:
            await _call_node(
                machine.address, "delete",
                f"containers/{agent_id}",
                params={"volumes": remove_volumes},
            )
        except Exception:
            pass  # Best-effort cleanup
    session.delete(a)
    session.commit()
    return {"deleted": agent_id, "volumes_removed": remove_volumes}


# ─────────────────────────────────────────────
# Passthrough: forward agent commands
# ─────────────────────────────────────────────

@app.api_route(
    "/agents/{agent_id}/call/{path:path}",
    methods=["GET", "POST", "PUT", "DELETE", "PATCH"],
    tags=["passthrough"],
)
async def forward_to_agent(agent_id: str, path: str, request: "Request", session: Session = Depends(get_session)):
    """Route any call through the correct Node Agent to the agent container."""
    from fastapi import Request
    a = session.get(Agent, agent_id)
    if not a:
        raise HTTPException(404, "Agent not found")
    machine = session.get(Machine, a.machine_id)
    if not machine:
        raise HTTPException(503, "Agent's machine is not registered")

    body = await request.body()
    headers = dict(request.headers)
    headers.pop("host", None)

    proxy_path = f"containers/{agent_id}/proxy/{path}"
    async with httpx.AsyncClient(timeout=60) as client:
        resp = await client.request(
            method=request.method,
            url=f"{machine.address.rstrip('/')}/{proxy_path}",
            content=body,
            headers=headers,
            params=dict(request.query_params),
        )
    from fastapi.responses import Response
    return Response(
        content=resp.content,
        status_code=resp.status_code,
        media_type=resp.headers.get("content-type", "application/json"),
    )
