"""
main.py — Scheduler API
Resource-aware, dependency-respecting task scheduler.
Fully decoupled — any system can submit tasks or DAGs via REST.
"""
import asyncio
import json
import os
import uuid
from datetime import datetime
from typing import Optional

import httpx
from fastapi import BackgroundTasks, FastAPI, HTTPException
from pydantic import BaseModel

from allocator import get_available_agents, pick_agent
from dag import TaskDAG
from queue import PriorityTaskQueue

REGISTRY_URL = os.environ.get("REGISTRY_URL", "http://registry:7700")

app = FastAPI(
    title="Aether Scheduler",
    description="DAG-aware, resource-conscious task scheduler for AI agent workloads.",
    version="1.0.0",
)

# In-memory state (swap for Redis/DB for production HA)
tasks: dict[str, dict] = {}
agent_load: dict[str, int] = {}  # agent_id -> active task count
task_queue = PriorityTaskQueue()


# ─────────────────────────────────────────────
# Models
# ─────────────────────────────────────────────

class TaskSpec(BaseModel):
    id: Optional[str] = None
    cmd: str
    deps: list[str] = []
    priority: int = 5             # 1=low, 10=critical
    affinity: Optional[str] = None  # e.g. "gpu", "high-ram"
    agent_id: Optional[str] = None  # Pin to specific agent
    timeout: int = 300


class DAGSubmitRequest(BaseModel):
    dag_id: Optional[str] = None
    tasks: list[TaskSpec]


class SingleTaskRequest(BaseModel):
    cmd: str
    priority: int = 5
    affinity: Optional[str] = None
    agent_id: Optional[str] = None
    timeout: int = 300


# ─────────────────────────────────────────────
# Internal task dispatch
# ─────────────────────────────────────────────

async def _dispatch_task(task_id: str):
    """Actually send the task to an agent and stream back the result."""
    task = tasks.get(task_id)
    if not task or task["status"] != "pending":
        return

    # Resolve agent
    if task.get("agent_id"):
        agent = {"id": task["agent_id"]}
    else:
        agents = await get_available_agents(require_tag=task.get("affinity"))
        agent = await pick_agent(agents, agent_load, require_affinity=task.get("affinity"))

    if not agent:
        tasks[task_id]["status"] = "failed"
        tasks[task_id]["error"] = "No available agents"
        return

    agent_id = agent["id"]
    agent_load[agent_id] = agent_load.get(agent_id, 0) + 1
    tasks[task_id].update({"status": "running", "agent_id": agent_id, "started_at": datetime.utcnow().isoformat()})

    try:
        async with httpx.AsyncClient(timeout=task["timeout"] + 5) as client:
            resp = await client.post(
                f"{REGISTRY_URL}/agents/{agent_id}/call/exec",
                json={"cmd": task["cmd"], "timeout": task["timeout"]},
            )
            result = resp.json()
            tasks[task_id].update({
                "status": "completed" if result.get("success") else "failed",
                "output": result.get("output", ""),
                "exit_code": result.get("exit_code"),
                "completed_at": datetime.utcnow().isoformat(),
            })
    except Exception as e:
        tasks[task_id].update({"status": "failed", "error": str(e)})
    finally:
        agent_load[agent_id] = max(0, agent_load.get(agent_id, 1) - 1)
        # If part of a DAG, check if downstream tasks are now unlocked
        dag_id = tasks[task_id].get("dag_id")
        if dag_id:
            await _advance_dag(dag_id)


async def _advance_dag(dag_id: str):
    """After a task completes, check if any downstream tasks are now ready."""
    dag_tasks = {tid: t for tid, t in tasks.items() if t.get("dag_id") == dag_id}
    completed = {tid for tid, t in dag_tasks.items() if t["status"] == "completed"}
    dag = TaskDAG()
    for tid, t in dag_tasks.items():
        dag.add_task(tid, t.get("deps", []))

    ready = dag.ready_tasks(completed)
    for tid in ready:
        if tasks[tid]["status"] == "pending":
            task_queue.push(tid, tasks[tid], tasks[tid]["priority"])
            asyncio.create_task(_dispatch_task(tid))


# ─────────────────────────────────────────────
# API Endpoints
# ─────────────────────────────────────────────

@app.get("/", tags=["health"])
async def root():
    return {"service": "scheduler", "pending": task_queue.size(), "total_tasks": len(tasks)}


@app.post("/tasks", tags=["tasks"])
async def submit_task(req: SingleTaskRequest, bg: BackgroundTasks):
    task_id = str(uuid.uuid4())
    tasks[task_id] = {
        "id": task_id,
        "cmd": req.cmd,
        "deps": [],
        "priority": req.priority,
        "affinity": req.affinity,
        "agent_id": req.agent_id,
        "timeout": req.timeout,
        "status": "pending",
        "submitted_at": datetime.utcnow().isoformat(),
    }
    task_queue.push(task_id, tasks[task_id], req.priority)
    bg.add_task(_dispatch_task, task_id)
    return {"task_id": task_id, "status": "pending"}


@app.post("/tasks/dag", tags=["tasks"])
async def submit_dag(req: DAGSubmitRequest):
    dag_id = req.dag_id or str(uuid.uuid4())

    # Build ID map (user-supplied IDs or auto-generate)
    specs = []
    id_map = {}   # user-defined id -> internal id
    for spec in req.tasks:
        internal_id = spec.id or str(uuid.uuid4())
        id_map[spec.id or internal_id] = internal_id
        specs.append((internal_id, spec))

    # Validate DAG structure
    dag = TaskDAG()
    for internal_id, spec in specs:
        mapped_deps = [id_map.get(d, d) for d in spec.deps]
        dag.add_task(internal_id, mapped_deps)

    errors = dag.validate()
    if errors:
        raise HTTPException(400, detail={"dag_errors": errors})

    # Register all tasks
    for internal_id, spec in specs:
        mapped_deps = [id_map.get(d, d) for d in spec.deps]
        tasks[internal_id] = {
            "id": internal_id,
            "dag_id": dag_id,
            "cmd": spec.cmd,
            "deps": mapped_deps,
            "priority": spec.priority,
            "affinity": spec.affinity,
            "agent_id": spec.agent_id,
            "timeout": spec.timeout,
            "status": "pending",
            "submitted_at": datetime.utcnow().isoformat(),
        }

    # Kick off tasks with no dependencies immediately
    completed: set[str] = set()
    ready = dag.ready_tasks(completed)
    for tid in ready:
        asyncio.create_task(_dispatch_task(tid))

    return {
        "dag_id": dag_id,
        "task_count": len(specs),
        "task_ids": [i for i, _ in specs],
    }


@app.get("/tasks", tags=["tasks"])
async def list_tasks(status: Optional[str] = None):
    result = list(tasks.values())
    if status:
        result = [t for t in result if t["status"] == status]
    return {"tasks": result, "count": len(result)}


@app.get("/tasks/queue", tags=["tasks"])
async def view_queue():
    return {"queue": task_queue.snapshot(), "size": task_queue.size()}


@app.get("/tasks/{task_id}", tags=["tasks"])
async def get_task(task_id: str):
    if task_id not in tasks:
        raise HTTPException(404, "Task not found")
    return tasks[task_id]


@app.delete("/tasks/{task_id}", tags=["tasks"])
async def cancel_task(task_id: str):
    if task_id not in tasks:
        raise HTTPException(404, "Task not found")
    if tasks[task_id]["status"] in ("completed", "failed"):
        raise HTTPException(400, "Task already finished")
    tasks[task_id]["status"] = "cancelled"
    task_queue.remove(task_id)
    return {"cancelled": task_id}


@app.get("/agents/{agent_id}/load", tags=["agents"])
async def get_agent_load(agent_id: str):
    active = [t for t in tasks.values() if t.get("agent_id") == agent_id and t["status"] == "running"]
    return {"agent_id": agent_id, "active_tasks": len(active), "tasks": active}
