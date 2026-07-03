"""
allocator.py — Resource-aware task-to-agent allocator for the Scheduler.
Queries the Registry for available agents, then picks the best one
based on capacity score, machine tags, and current task load.
"""
import httpx
import os

REGISTRY_URL = os.environ.get("REGISTRY_URL", "http://registry:7700")


async def get_available_agents(require_tag: str | None = None) -> list[dict]:
    """Fetch all running agents from the Registry."""
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.get(f"{REGISTRY_URL}/agents", params={"status": "running"})
        resp.raise_for_status()
        agents = resp.json().get("agents", [])

    if require_tag:
        # Filter agents whose machine has the required tag
        agents = [a for a in agents if require_tag in (a.get("tags") or "")]

    return agents


async def get_machine_capacity(machine_id: str) -> float:
    """Get capacity score for a machine (0–100, higher = more free)."""
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            resp = await client.get(f"{REGISTRY_URL}/machines/{machine_id}/capacity")
            return resp.json().get("capacity_score", 50.0)
    except Exception:
        return 50.0  # Default to neutral score on error


async def pick_agent(
    agents: list[dict],
    agent_load: dict[str, int],      # agent_id -> number of active tasks
    require_affinity: str | None = None,
) -> dict | None:
    """
    Pick the best agent for a new task.
    Scoring: capacity_score * 0.6 + inverse_load * 0.4
    """
    if not agents:
        return None

    # Filter by affinity tag if required
    if require_affinity:
        tagged = [a for a in agents if require_affinity in (a.get("tags") or "")]
        if tagged:
            agents = tagged

    scored = []
    for agent in agents:
        capacity = await get_machine_capacity(agent["machine_id"])
        load = agent_load.get(agent["id"], 0)
        load_score = max(0, 100 - (load * 20))  # Each active task costs 20 points
        score = capacity * 0.6 + load_score * 0.4
        scored.append((score, agent))

    scored.sort(key=lambda x: x[0], reverse=True)
    return scored[0][1] if scored else None
