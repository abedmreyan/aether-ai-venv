"""
main.py — Aether Dashboard Service
Phases: Proxy, Projects, Domains, Auth (JWT), Health Monitor, Traffic (Caddy), Version History.
"""
import asyncio, base64, json, logging, os, ssl, socket, time
from collections import deque
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional, List

import httpx, docker
from fastapi import FastAPI, HTTPException, Depends, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from fastapi.staticfiles import StaticFiles
from jose import JWTError, jwt
from passlib.context import CryptContext
from pydantic import BaseModel

# ── Config ──────────────────────────────────────────────────────────────────
REGISTRY_URL   = os.environ.get("REGISTRY_URL",   "http://registry:7700")
SCHEDULER_URL  = os.environ.get("SCHEDULER_URL",  "http://scheduler:7600")
HOSTING_URL    = os.environ.get("HOSTING_URL",    "http://hosting:7500")
NODE_AGENT_URL = os.environ.get("NODE_AGENT_URL", "http://node-agent:7800")
CADDY_CONTAINER = os.environ.get("CADDY_CONTAINER", "aidevenv-caddy-1")

AUTH_SECRET   = os.environ.get("AUTH_SECRET", "CHANGE_ME_IN_PRODUCTION_32chars!")
ALGORITHM     = "HS256"
TOKEN_EXPIRE_MINUTES   = 60 * 24       # 24 h
APIKEY_EXPIRE_DAYS     = 365

ADMIN_USER     = os.environ.get("DASHBOARD_ADMIN_USER", "admin")
ADMIN_PASSWORD = os.environ.get("DASHBOARD_ADMIN_PASSWORD", "aether-admin-2024")

DATA_DIR = Path("/app/data")
DATA_DIR.mkdir(parents=True, exist_ok=True)
PROJECTS_FILE  = DATA_DIR / "projects.json"
DOMAINS_FILE   = DATA_DIR / "domains.json"
HEALTH_FILE    = DATA_DIR / "health.json"
TRAFFIC_FILE   = DATA_DIR / "traffic.json"
CREDS_FILE     = DATA_DIR / "credentials.json"
APIKEYS_FILE   = DATA_DIR / "api_keys.json"

HEALTH_HISTORY_SIZE = 48
TRAFFIC_HISTORY_SIZE = 2880  # 24 h @ 30 s

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("dashboard")

pwd_ctx = CryptContext(schemes=["bcrypt"], deprecated="auto")
oauth2  = OAuth2PasswordBearer(tokenUrl="/auth/login", auto_error=False)

STATIC_DIR = Path(__file__).parent / "static"

app = FastAPI(title="Aether Dashboard", version="2.0.0", docs_url="/docs")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

# ── In-memory traffic ring buffer ────────────────────────────────────────────
_traffic: dict[str, deque] = {}   # full_domain → deque of {ts, req, bytes_in, bytes_out, errors}

# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _now() -> str:
    return datetime.now(timezone.utc).isoformat()

def _load(p: Path) -> dict:
    try: return json.loads(p.read_text()) if p.exists() else {}
    except: return {}

def _save(p: Path, d):
    p.write_text(json.dumps(d, indent=2, default=str))

async def _get(url: str, token: str | None = None) -> dict:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            r = await c.get(url, headers=headers)
            r.raise_for_status()
            return r.json()
    except httpx.ConnectError:
        raise HTTPException(503, f"Unreachable: {url}")
    except httpx.HTTPStatusError as e:
        raise HTTPException(e.response.status_code, str(e))
    except Exception as e:
        raise HTTPException(500, str(e))

async def _delete_site(site_id: str):
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            await c.delete(f"{HOSTING_URL}/sites/{site_id}")
    except Exception as e:
        logger.warning(f"Could not remove site {site_id}: {e}")

async def _stop_site(site_id: str):
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            await c.put(f"{HOSTING_URL}/sites/{site_id}", json={})
    except Exception as e:
        logger.warning(f"Could not stop site {site_id}: {e}")

# ─────────────────────────────────────────────────────────────────────────────
# Auth
# ─────────────────────────────────────────────────────────────────────────────

def _ensure_default_admin():
    creds = _load(CREDS_FILE)
    if ADMIN_USER not in creds:
        creds[ADMIN_USER] = {"hashed": pwd_ctx.hash(ADMIN_PASSWORD), "role": "admin"}
        _save(CREDS_FILE, creds)

def _make_token(data: dict, expires_delta: timedelta) -> str:
    payload = {**data, "exp": datetime.utcnow() + expires_delta}
    return jwt.encode(payload, AUTH_SECRET, algorithm=ALGORITHM)

def _verify_token(token: str) -> dict:
    try:
        return jwt.decode(token, AUTH_SECRET, algorithms=[ALGORITHM])
    except JWTError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or expired token",
                            headers={"WWW-Authenticate": "Bearer"})

async def get_current_user(token: str = Depends(oauth2)) -> dict:
    if not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated",
                            headers={"WWW-Authenticate": "Bearer"})
    # check API keys too
    keys = _load(APIKEYS_FILE)
    if token in keys:
        k = keys[token]
        if k.get("expires_at") and datetime.fromisoformat(k["expires_at"]) < datetime.utcnow():
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "API key expired")
        return {"sub": k["name"], "role": k.get("role", "admin"), "via": "api_key"}
    return _verify_token(token)

# ─────────────────────────────────────────────────────────────────────────────
# Health polling
# ─────────────────────────────────────────────────────────────────────────────

async def _check_domain(domain: str) -> dict:
    ts = _now()
    result = {"domain": domain, "ts": ts, "up": False, "status": None,
              "latency_ms": None, "ssl_days": None, "error": None}
    try:
        t0 = time.monotonic()
        async with httpx.AsyncClient(timeout=8, follow_redirects=True) as c:
            r = await c.get(f"https://{domain}", headers={"Host": domain})
        result["latency_ms"] = round((time.monotonic() - t0) * 1000)
        result["status"] = r.status_code
        result["up"] = r.status_code < 500
    except httpx.ConnectError:
        # Try HTTP fallback
        try:
            t0 = time.monotonic()
            async with httpx.AsyncClient(timeout=8) as c:
                r = await c.get(f"http://{domain}")
            result["latency_ms"] = round((time.monotonic() - t0) * 1000)
            result["status"] = r.status_code
            result["up"] = r.status_code < 500
        except Exception as e:
            result["error"] = str(e)
    except Exception as e:
        result["error"] = str(e)
    # SSL cert expiry
    try:
        ctx = ssl.create_default_context()
        with socket.create_connection((domain, 443), timeout=5) as sock:
            with ctx.wrap_socket(sock, server_hostname=domain) as ssock:
                cert = ssock.getpeercert()
                not_after = datetime.strptime(cert["notAfter"], "%b %d %H:%M:%S %Y %Z")
                result["ssl_days"] = (not_after - datetime.utcnow()).days
    except Exception:
        pass
    return result

async def _health_poller():
    await asyncio.sleep(30)  # initial delay to let services start
    while True:
        try:
            projects = _load(PROJECTS_FILE)
            health = _load(HEALTH_FILE)
            for pid, proj in projects.items():
                for sub, s in proj.get("subdomains", {}).items():
                    domain = s.get("full_domain")
                    if not domain:
                        continue
                    result = await _check_domain(domain)
                    if domain not in health:
                        health[domain] = []
                    health[domain].append(result)
                    if len(health[domain]) > HEALTH_HISTORY_SIZE:
                        health[domain] = health[domain][-HEALTH_HISTORY_SIZE:]
            _save(HEALTH_FILE, health)
        except Exception as e:
            logger.warning(f"[health] poller error: {e}")
        await asyncio.sleep(60)

# ─────────────────────────────────────────────────────────────────────────────
# Caddy log tailing (traffic)
# ─────────────────────────────────────────────────────────────────────────────

def _get_docker_client():
    try:
        c = docker.from_env()
        c.ping()
        return c
    except Exception:
        try:
            c = docker.DockerClient(base_url="unix:///var/run/docker.sock")
            c.ping()
            return c
        except Exception:
            return None

async def _caddy_log_tailer():
    await asyncio.sleep(15)
    traffic = _load(TRAFFIC_FILE)
    dc = _get_docker_client()
    if dc is None:
        logger.warning("[traffic] Docker client unavailable — traffic tracking disabled")
        return

    # Rolling window aggregator: domain → {req, errors, bytes_in, bytes_out}
    window: dict[str, dict] = {}
    last_flush = time.monotonic()

    while True:
        try:
            container = dc.containers.get(CADDY_CONTAINER)
            for line in container.logs(stream=True, follow=False, tail=500):
                try:
                    entry = json.loads(line.decode().strip())
                    host = entry.get("request", {}).get("host", "")
                    if not host:
                        continue
                    if host not in window:
                        window[host] = {"req": 0, "errors": 0, "bytes_out": 0}
                    window[host]["req"] += 1
                    if entry.get("status", 200) >= 500:
                        window[host]["errors"] += 1
                    window[host]["bytes_out"] += entry.get("size", 0)
                except Exception:
                    pass

            # Flush every 30s
            now = time.monotonic()
            if now - last_flush >= 30:
                ts = _now()
                for domain, stats in window.items():
                    if domain not in traffic:
                        traffic[domain] = []
                    traffic[domain].append({"ts": ts, **stats})
                    if len(traffic[domain]) > TRAFFIC_HISTORY_SIZE:
                        traffic[domain] = traffic[domain][-TRAFFIC_HISTORY_SIZE:]
                _save(TRAFFIC_FILE, traffic)
                window = {}
                last_flush = now
        except Exception as e:
            logger.warning(f"[traffic] error: {e}")
        await asyncio.sleep(30)

# ─────────────────────────────────────────────────────────────────────────────
# Startup
# ─────────────────────────────────────────────────────────────────────────────

@app.on_event("startup")
async def startup():
    _ensure_default_admin()
    asyncio.create_task(_health_poller())
    asyncio.create_task(_caddy_log_tailer())

# ─────────────────────────────────────────────────────────────────────────────
# SPA
# ─────────────────────────────────────────────────────────────────────────────

@app.get("/", response_class=HTMLResponse)
async def index():
    return HTMLResponse((STATIC_DIR / "index.html").read_text())

@app.get("/agent", response_class=HTMLResponse)
async def agent_docs():
    p = STATIC_DIR / "agent_api.html"
    if p.exists():
        return HTMLResponse(p.read_text())
    return HTMLResponse("<h1>Agent API docs — coming soon</h1>")

# ─────────────────────────────────────────────────────────────────────────────
# Auth endpoints
# ─────────────────────────────────────────────────────────────────────────────

class LoginRequest(BaseModel):
    username: str
    password: str

class ApiKeyCreate(BaseModel):
    name: str
    role: str = "admin"
    expires_days: int = 365

@app.post("/auth/login")
async def login(req: LoginRequest):
    creds = _load(CREDS_FILE)
    user = creds.get(req.username)
    if not user or not pwd_ctx.verify(req.password, user["hashed"]):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid credentials")
    token = _make_token({"sub": req.username, "role": user["role"]},
                        timedelta(minutes=TOKEN_EXPIRE_MINUTES))
    return {"access_token": token, "token_type": "bearer",
            "username": req.username, "role": user["role"]}

@app.get("/auth/me")
async def me(user: dict = Depends(get_current_user)):
    return user

@app.post("/auth/api-keys", status_code=201)
async def create_api_key(req: ApiKeyCreate, user: dict = Depends(get_current_user)):
    keys = _load(APIKEYS_FILE)
    token = base64.urlsafe_b64encode(os.urandom(32)).decode()
    expires_at = (datetime.utcnow() + timedelta(days=req.expires_days)).isoformat()
    keys[token] = {"name": req.name, "role": req.role, "created_at": _now(),
                   "expires_at": expires_at, "created_by": user["sub"]}
    _save(APIKEYS_FILE, keys)
    return {"key": token, "name": req.name, "expires_at": expires_at}

@app.get("/auth/api-keys")
async def list_api_keys(user: dict = Depends(get_current_user)):
    keys = _load(APIKEYS_FILE)
    return {"keys": [{"name": v["name"], "role": v["role"], "created_at": v["created_at"],
                      "expires_at": v["expires_at"], "key_prefix": k[:8] + "…"}
                     for k, v in keys.items()]}

@app.delete("/auth/api-keys/{prefix}")
async def revoke_api_key(prefix: str, user: dict = Depends(get_current_user)):
    keys = _load(APIKEYS_FILE)
    to_del = [k for k in keys if k.startswith(prefix)]
    if not to_del:
        raise HTTPException(404, "Key not found")
    for k in to_del:
        del keys[k]
    _save(APIKEYS_FILE, keys)
    return {"revoked": prefix}

@app.post("/auth/change-password")
async def change_password(body: dict, user: dict = Depends(get_current_user)):
    creds = _load(CREDS_FILE)
    username = user["sub"]
    if not pwd_ctx.verify(body.get("current_password", ""), creds[username]["hashed"]):
        raise HTTPException(400, "Current password incorrect")
    creds[username]["hashed"] = pwd_ctx.hash(body["new_password"])
    _save(CREDS_FILE, creds)
    return {"changed": True}

# ─────────────────────────────────────────────────────────────────────────────
# Proxy — Registry
# ─────────────────────────────────────────────────────────────────────────────

@app.get("/api/machines")
async def api_machines(user=Depends(get_current_user)):
    return await _get(f"{REGISTRY_URL}/machines")

@app.get("/api/agents")
async def api_agents(status: str = None, machine_id: str = None, user=Depends(get_current_user)):
    url = f"{REGISTRY_URL}/agents"
    p = {}
    if status:     p["status"]     = status
    if machine_id: p["machine_id"] = machine_id
    if p: url += "?" + "&".join(f"{k}={v}" for k, v in p.items())
    return await _get(url)

# ─────────────────────────────────────────────────────────────────────────────
# Proxy — Scheduler
# ─────────────────────────────────────────────────────────────────────────────

@app.get("/api/tasks")
async def api_tasks(status: str = None, user=Depends(get_current_user)):
    url = f"{SCHEDULER_URL}/tasks"
    if status: url += f"?status={status}"
    return await _get(url)

@app.get("/api/tasks/queue")
async def api_task_queue(user=Depends(get_current_user)):
    return await _get(f"{SCHEDULER_URL}/tasks/queue")

# ─────────────────────────────────────────────────────────────────────────────
# Proxy — Hosting
# ─────────────────────────────────────────────────────────────────────────────

@app.get("/api/sites")
async def api_sites(user=Depends(get_current_user)):
    return await _get(f"{HOSTING_URL}/sites")

@app.get("/api/sites/{site_id}/logs")
async def api_site_logs(site_id: str, tail: int = 100, user=Depends(get_current_user)):
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(f"{HOSTING_URL}/sites/{site_id}/logs", params={"tail": tail})
            return JSONResponse({"logs": r.text}, status_code=r.status_code)
    except Exception as e:
        raise HTTPException(500, str(e))

# ─────────────────────────────────────────────────────────────────────────────
# Proxy — Node Agent
# ─────────────────────────────────────────────────────────────────────────────

@app.get("/api/node/health")
async def api_node_health(user=Depends(get_current_user)):
    return await _get(f"{NODE_AGENT_URL}/health")

# ─────────────────────────────────────────────────────────────────────────────
# Proxy — Registry write + detail routes
# ─────────────────────────────────────────────────────────────────────────────

@app.post("/api/agents", status_code=201)
async def api_create_agent(request: Request, user=Depends(get_current_user)):
    body = await request.json()
    try:
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post(f"{REGISTRY_URL}/agents", json=body)
            return JSONResponse(r.json(), status_code=r.status_code)
    except Exception as e:
        raise HTTPException(500, str(e))

@app.delete("/api/agents/{agent_id}")
async def api_delete_agent(agent_id: str, user=Depends(get_current_user)):
    try:
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.delete(f"{REGISTRY_URL}/agents/{agent_id}")
            return JSONResponse(r.json() if r.content else {}, status_code=r.status_code)
    except Exception as e:
        raise HTTPException(500, str(e))

@app.patch("/api/agents/{agent_id}")
async def api_update_agent(agent_id: str, request: Request, user=Depends(get_current_user)):
    body = await request.json()
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.patch(f"{REGISTRY_URL}/agents/{agent_id}", json=body)
            return JSONResponse(r.json(), status_code=r.status_code)
    except Exception as e:
        raise HTTPException(500, str(e))

@app.get("/api/agents/{agent_id}/load")
async def api_agent_load(agent_id: str, user=Depends(get_current_user)):
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            r = await c.get(f"{SCHEDULER_URL}/agents/{agent_id}/load")
            return JSONResponse(r.json(), status_code=r.status_code)
    except Exception:
        return JSONResponse({"active_tasks": 0})

@app.get("/api/machines/{machine_id}/capacity")
async def api_machine_capacity(machine_id: str, user=Depends(get_current_user)):
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            r = await c.get(f"{REGISTRY_URL}/machines/{machine_id}/capacity")
            return JSONResponse(r.json(), status_code=r.status_code)
    except Exception as e:
        raise HTTPException(500, str(e))

# ─────────────────────────────────────────────────────────────────────────────
# Proxy — Scheduler write + detail routes
# ─────────────────────────────────────────────────────────────────────────────

@app.get("/api/tasks/{task_id}")
async def api_task_detail(task_id: str, user=Depends(get_current_user)):
    return await _get(f"{SCHEDULER_URL}/tasks/{task_id}")

@app.post("/api/tasks", status_code=201)
async def api_submit_task(request: Request, user=Depends(get_current_user)):
    body = await request.json()
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.post(f"{SCHEDULER_URL}/tasks", json=body)
            return JSONResponse(r.json(), status_code=r.status_code)
    except Exception as e:
        raise HTTPException(500, str(e))

@app.delete("/api/tasks/{task_id}")
async def api_cancel_task(task_id: str, user=Depends(get_current_user)):
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.delete(f"{SCHEDULER_URL}/tasks/{task_id}")
            return JSONResponse(r.json() if r.content else {}, status_code=r.status_code)
    except Exception as e:
        raise HTTPException(500, str(e))

@app.post("/api/tasks/dag", status_code=201)
async def api_submit_dag(request: Request, user=Depends(get_current_user)):
    body = await request.json()
    try:
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post(f"{SCHEDULER_URL}/tasks/dag", json=body)
            return JSONResponse(r.json(), status_code=r.status_code)
    except Exception as e:
        raise HTTPException(500, str(e))

# ─────────────────────────────────────────────────────────────────────────────
# Proxy — Hosting write routes
# ─────────────────────────────────────────────────────────────────────────────

@app.put("/api/sites/{site_id}")
async def api_update_site(site_id: str, request: Request, user=Depends(get_current_user)):
    body = await request.json()
    try:
        async with httpx.AsyncClient(timeout=60) as c:
            r = await c.put(f"{HOSTING_URL}/sites/{site_id}", json=body)
            return JSONResponse(r.json(), status_code=r.status_code)
    except Exception as e:
        raise HTTPException(500, str(e))

@app.post("/api/sites/{site_id}/ssl")
async def api_site_ssl(site_id: str, user=Depends(get_current_user)):
    try:
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.post(f"{HOSTING_URL}/sites/{site_id}/ssl")
            return JSONResponse(r.json() if r.content else {"status": "ok"}, status_code=r.status_code)
    except Exception as e:
        raise HTTPException(500, str(e))

# ─────────────────────────────────────────────────────────────────────────────
# Proxy — Agent Runtime (shell / browser / vault / files) via Node Agent
# ─────────────────────────────────────────────────────────────────────────────

@app.api_route("/api/agents/{agent_id}/call/{path:path}", methods=["GET","POST","PUT","DELETE","PATCH"])
async def api_agent_call(agent_id: str, path: str, request: Request, user=Depends(get_current_user)):
    """Forward any method+path to the agent runtime via the Node Agent proxy."""
    body = None
    if request.method in ("POST", "PUT", "PATCH"):
        try:
            body = await request.json()
        except Exception:
            body = None
    params = dict(request.query_params)
    try:
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.request(
                method=request.method,
                url=f"{NODE_AGENT_URL}/{agent_id}/proxy/{path}",
                json=body,
                params=params,
            )
            try:
                return JSONResponse(r.json(), status_code=r.status_code)
            except Exception:
                return JSONResponse({"output": r.text}, status_code=r.status_code)
    except httpx.ConnectError:
        raise HTTPException(503, f"Agent {agent_id} unreachable")
    except Exception as e:
        raise HTTPException(500, str(e))

# ─────────────────────────────────────────────────────────────────────────────
# Proxy — Node Agent container lifecycle
# ─────────────────────────────────────────────────────────────────────────────

@app.post("/api/node/containers/{agent_id}/start")
async def api_container_start(agent_id: str, user=Depends(get_current_user)):
    try:
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post(f"{NODE_AGENT_URL}/containers/{agent_id}/start")
            return JSONResponse(r.json() if r.content else {}, status_code=r.status_code)
    except Exception as e:
        raise HTTPException(500, str(e))

@app.post("/api/node/containers/{agent_id}/stop")
async def api_container_stop(agent_id: str, user=Depends(get_current_user)):
    try:
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post(f"{NODE_AGENT_URL}/containers/{agent_id}/stop")
            return JSONResponse(r.json() if r.content else {}, status_code=r.status_code)
    except Exception as e:
        raise HTTPException(500, str(e))

@app.post("/api/node/containers/{agent_id}/restart")
async def api_container_restart(agent_id: str, user=Depends(get_current_user)):
    try:
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post(f"{NODE_AGENT_URL}/containers/{agent_id}/restart")
            return JSONResponse(r.json() if r.content else {}, status_code=r.status_code)
    except Exception as e:
        raise HTTPException(500, str(e))

@app.post("/api/node/containers/{agent_id}/snapshot")
async def api_container_snapshot(agent_id: str, request: Request, user=Depends(get_current_user)):
    body = await request.json() if request.headers.get("content-type","").startswith("application/json") else {}
    try:
        async with httpx.AsyncClient(timeout=60) as c:
            r = await c.post(f"{NODE_AGENT_URL}/containers/{agent_id}/snapshot", json=body)
            return JSONResponse(r.json() if r.content else {}, status_code=r.status_code)
    except Exception as e:
        raise HTTPException(500, str(e))

# ─────────────────────────────────────────────────────────────────────────────
# Aggregate — Overview
# ─────────────────────────────────────────────────────────────────────────────

@app.get("/api/overview")
async def api_overview(user=Depends(get_current_user)):
    r = {"nodes": 0, "agents": 0, "tasks_running": 0, "tasks_pending": 0,
         "sites": 0, "node_health": None, "errors": []}
    for label, url in [
        ("registry.machines",  f"{REGISTRY_URL}/machines"),
        ("registry.agents",    f"{REGISTRY_URL}/agents"),
        ("scheduler.tasks",    f"{SCHEDULER_URL}/tasks"),
        ("hosting.sites",      f"{HOSTING_URL}/sites"),
        ("node-agent.health",  f"{NODE_AGENT_URL}/health"),
    ]:
        try:
            async with httpx.AsyncClient(timeout=4) as c:
                d = (await c.get(url)).json()
                if "machines" in d: r["nodes"]          = len(d["machines"])
                if "agents"   in d: r["agents"]         = len(d["agents"])
                if "tasks"    in d:
                    r["tasks_running"] = sum(1 for t in d["tasks"] if t.get("status") == "running")
                    r["tasks_pending"] = sum(1 for t in d["tasks"] if t.get("status") == "pending")
                if "sites"    in d: r["sites"]          = len(d["sites"])
                if "cpu_percent" in d: r["node_health"] = d
        except Exception as e:
            r["errors"].append(f"{label}: {e}")
    return r

# ─────────────────────────────────────────────────────────────────────────────
# Domains
# ─────────────────────────────────────────────────────────────────────────────

class DomainCreate(BaseModel):
    domain: str
    notes: Optional[str] = None

@app.get("/api/domains")
async def list_domains(user=Depends(get_current_user)):
    return {"domains": list(_load(DOMAINS_FILE).values())}

@app.post("/api/domains", status_code=201)
async def create_domain(req: DomainCreate, request: Request, user=Depends(get_current_user)):
    data = _load(DOMAINS_FILE)
    domain = req.domain.strip().lower().rstrip(".")
    if domain in data:
        raise HTTPException(409, f"Domain '{domain}' already registered")
    host = request.headers.get("host", "").split(":")[0]
    data[domain] = {"domain": domain, "notes": req.notes or "", "server_host": host, "created_at": _now()}
    _save(DOMAINS_FILE, data)
    return data[domain]

@app.delete("/api/domains/{domain}")
async def delete_domain(domain: str, user=Depends(get_current_user)):
    data = _load(DOMAINS_FILE)
    domain = domain.strip().lower().rstrip(".")
    projects = _load(PROJECTS_FILE)
    for pid, proj in projects.items():
        if proj.get("base_domain") == domain:
            raise HTTPException(409, f"Domain used by project '{pid}'")
    if domain not in data:
        raise HTTPException(404, "Domain not found")
    del data[domain]
    _save(DOMAINS_FILE, data)
    return {"deleted": domain}

# ─────────────────────────────────────────────────────────────────────────────
# Projects
# ─────────────────────────────────────────────────────────────────────────────

class ProjectCreate(BaseModel):
    id: str
    name: str
    base_domain: str
    description: Optional[str] = None

class SubdomainDeploy(BaseModel):
    subdomain: str
    image: str
    internal_port: int = 8080
    env_vars: Optional[dict] = None
    environment: str = "production"   # "production" | "staging"
    notes: Optional[str] = None

def _build_site_id(pid: str, sub: str, env: str) -> str:
    return f"{pid}-{sub}" if env == "production" else f"{pid}-{sub}-staging"

def _build_full_domain(sub: str, base: str, env: str) -> str:
    if env == "production":
        return f"{sub}.{base}"
    return f"{sub}-staging.{base}"

@app.get("/api/projects")
async def list_projects(user=Depends(get_current_user)):
    return {"projects": list(_load(PROJECTS_FILE).values())}

@app.post("/api/projects", status_code=201)
async def create_project(req: ProjectCreate, user=Depends(get_current_user)):
    data = _load(PROJECTS_FILE)
    pid = req.id.strip().lower().replace(" ", "-")
    if pid in data:
        raise HTTPException(409, f"Project '{pid}' already exists")
    data[pid] = {"id": pid, "name": req.name, "base_domain": req.base_domain.strip().lower().rstrip("."),
                 "description": req.description or "", "subdomains": {},
                 "status": "active", "created_at": _now()}
    _save(PROJECTS_FILE, data)
    return data[pid]

@app.get("/api/projects/{pid}")
async def get_project(pid: str, user=Depends(get_current_user)):
    data = _load(PROJECTS_FILE)
    if pid not in data:
        raise HTTPException(404, "Project not found")
    return data[pid]

@app.post("/api/projects/{pid}/subdomains", status_code=201)
async def deploy_subdomain(pid: str, req: SubdomainDeploy, user=Depends(get_current_user)):
    data = _load(PROJECTS_FILE)
    if pid not in data:
        raise HTTPException(404, "Project not found")
    proj = data[pid]
    sub  = req.subdomain.strip().lower()
    env  = req.environment.lower()
    slot_key    = f"{sub}:{env}"
    site_id     = _build_site_id(pid, sub, env)
    full_domain = _build_full_domain(sub, proj["base_domain"], env)

    payload = {"site_id": site_id, "image": req.image, "domain": full_domain,
               "internal_port": req.internal_port, "env_vars": req.env_vars or {}}
    try:
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post(f"{HOSTING_URL}/sites", json=payload)
            r.raise_for_status()
            hosting_resp = r.json()
    except httpx.HTTPStatusError as e:
        raise HTTPException(e.response.status_code, f"Hosting Manager: {e.response.text}")
    except Exception as e:
        raise HTTPException(500, f"Hosting Manager unreachable: {e}")

    now = _now()
    existing = proj["subdomains"].get(slot_key, {})
    history  = existing.get("history", [])
    if existing.get("image"):
        history.append({"image": existing["image"], "deployed_at": existing.get("deployed_at"),
                        "environment": env, "deployed_by": "rollback_source", "notes": ""})
    history.append({"image": req.image, "deployed_at": now, "environment": env,
                    "deployed_by": user["sub"], "notes": req.notes or ""})
    if len(history) > 20:
        history = history[-20:]

    proj["subdomains"][slot_key] = {
        "subdomain": sub, "environment": env, "full_domain": full_domain,
        "site_id": site_id, "image": req.image, "internal_port": req.internal_port,
        "env_vars": req.env_vars or {}, "deployed_at": now, "hosting": hosting_resp,
        "history": history,
    }
    _save(PROJECTS_FILE, data)
    return proj["subdomains"][slot_key]

@app.get("/api/projects/{pid}/subdomains/{slot}/history")
async def get_history(pid: str, slot: str, user=Depends(get_current_user)):
    data = _load(PROJECTS_FILE)
    if pid not in data:
        raise HTTPException(404, "Project not found")
    sub_data = data[pid]["subdomains"].get(slot)
    if not sub_data:
        raise HTTPException(404, "Subdomain not found")
    return {"history": sub_data.get("history", [])}

@app.post("/api/projects/{pid}/subdomains/{slot}/rollback")
async def rollback_subdomain(pid: str, slot: str, user=Depends(get_current_user)):
    data = _load(PROJECTS_FILE)
    if pid not in data:
        raise HTTPException(404, "Project not found")
    sub_data = data[pid]["subdomains"].get(slot)
    if not sub_data:
        raise HTTPException(404, "Subdomain not found")
    history = sub_data.get("history", [])
    # find last deploy that isn't the current image
    prev = next((h for h in reversed(history[:-1]) if h.get("image") != sub_data["image"]), None)
    if not prev:
        raise HTTPException(409, "No previous version to roll back to")

    req = SubdomainDeploy(subdomain=sub_data["subdomain"], image=prev["image"],
                          internal_port=sub_data["internal_port"],
                          env_vars=sub_data["env_vars"],
                          environment=sub_data["environment"],
                          notes=f"Rollback to {prev['image']} by {user['sub']}")
    return await deploy_subdomain(pid, req, user)

@app.delete("/api/projects/{pid}/subdomains/{slot}")
async def remove_subdomain(pid: str, slot: str, user=Depends(get_current_user)):
    data = _load(PROJECTS_FILE)
    if pid not in data:
        raise HTTPException(404, "Project not found")
    proj = data[pid]
    if slot not in proj["subdomains"]:
        raise HTTPException(404, "Subdomain not found")
    await _delete_site(proj["subdomains"][slot]["site_id"])
    del proj["subdomains"][slot]
    _save(PROJECTS_FILE, data)
    return {"deleted": slot}

@app.post("/api/projects/{pid}/shutdown")
async def shutdown_project(pid: str, user=Depends(get_current_user)):
    data = _load(PROJECTS_FILE)
    if pid not in data:
        raise HTTPException(404, "Project not found")
    proj = data[pid]
    stopped = []
    for slot, s in proj["subdomains"].items():
        await _stop_site(s["site_id"])
        stopped.append(s["site_id"])
    proj["status"] = "stopped"
    _save(PROJECTS_FILE, data)
    return {"shutdown": pid, "sites_stopped": stopped}

@app.delete("/api/projects/{pid}")
async def delete_project(pid: str, user=Depends(get_current_user)):
    data = _load(PROJECTS_FILE)
    if pid not in data:
        raise HTTPException(404, "Project not found")
    removed = []
    for slot, s in data[pid]["subdomains"].items():
        await _delete_site(s["site_id"])
        removed.append(s["site_id"])
    del data[pid]
    _save(PROJECTS_FILE, data)
    return {"deleted": pid, "sites_removed": removed}

# ─────────────────────────────────────────────────────────────────────────────
# Health endpoints
# ─────────────────────────────────────────────────────────────────────────────

@app.get("/api/health/subdomains")
async def health_all(user=Depends(get_current_user)):
    h = _load(HEALTH_FILE)
    summary = {}
    for domain, records in h.items():
        latest = records[-1] if records else {}
        summary[domain] = {**latest, "history": records}
    return {"health": summary}

@app.get("/api/health/subdomains/{domain:path}")
async def health_domain(domain: str, user=Depends(get_current_user)):
    h = _load(HEALTH_FILE)
    if domain not in h:
        raise HTTPException(404, "No health data for this domain yet")
    return {"domain": domain, "history": h[domain]}

@app.post("/api/health/check/{domain:path}")
async def health_check_now(domain: str, user=Depends(get_current_user)):
    result = await _check_domain(domain)
    h = _load(HEALTH_FILE)
    if domain not in h:
        h[domain] = []
    h[domain].append(result)
    if len(h[domain]) > HEALTH_HISTORY_SIZE:
        h[domain] = h[domain][-HEALTH_HISTORY_SIZE:]
    _save(HEALTH_FILE, h)
    return result

# ─────────────────────────────────────────────────────────────────────────────
# Traffic endpoints
# ─────────────────────────────────────────────────────────────────────────────

@app.get("/api/traffic")
async def traffic_summary(user=Depends(get_current_user)):
    t = _load(TRAFFIC_FILE)
    result = {}
    for domain, records in t.items():
        total_req = sum(r.get("req", 0) for r in records)
        total_err = sum(r.get("errors", 0) for r in records)
        total_bytes = sum(r.get("bytes_out", 0) for r in records)
        recent = records[-12:] if records else []  # last ~6 min
        result[domain] = {"total_requests": total_req, "total_errors": total_err,
                          "total_bytes_out": total_bytes, "recent": recent}
    return {"traffic": result}

@app.get("/api/traffic/{domain:path}")
async def traffic_domain(domain: str, user=Depends(get_current_user)):
    t = _load(TRAFFIC_FILE)
    if domain not in t:
        raise HTTPException(404, "No traffic data for this domain")
    return {"domain": domain, "records": t[domain]}

# ─────────────────────────────────────────────────────────────────────────────
# Agent API (machine-readable)
# ─────────────────────────────────────────────────────────────────────────────

@app.get("/api/agent/describe")
async def agent_describe(request: Request, user=Depends(get_current_user)):
    base = str(request.base_url).rstrip("/")
    return {
        "name": "Aether Infrastructure Manager",
        "version": "2.0",
        "base_url": base,
        "auth": "Bearer token — POST /auth/login to get token",
        "capabilities": ["projects", "domains", "deployments", "health", "traffic", "nodes", "agents", "tasks"],
        "endpoints": [
            {"method": "GET",  "path": "/api/overview",        "description": "System-wide status summary"},
            {"method": "GET",  "path": "/api/projects",        "description": "List all projects"},
            {"method": "POST", "path": "/api/projects",        "description": "Create project (id, name, base_domain, description)"},
            {"method": "POST", "path": "/api/projects/{pid}/subdomains", "description": "Deploy subdomain (subdomain, image, internal_port, environment, env_vars, notes)"},
            {"method": "POST", "path": "/api/projects/{pid}/subdomains/{slot}/rollback", "description": "Rollback subdomain to previous image"},
            {"method": "DELETE","path": "/api/projects/{pid}/subdomains/{slot}", "description": "Remove subdomain and its container"},
            {"method": "POST", "path": "/api/projects/{pid}/shutdown", "description": "Stop all containers in a project"},
            {"method": "DELETE","path": "/api/projects/{pid}", "description": "Delete project and all containers"},
            {"method": "GET",  "path": "/api/domains",         "description": "List registered base domains"},
            {"method": "POST", "path": "/api/domains",         "description": "Register base domain (domain, notes)"},
            {"method": "GET",  "path": "/api/health/subdomains","description": "Health status of all subdomains"},
            {"method": "POST", "path": "/api/health/check/{domain}", "description": "Immediate health check for one domain"},
            {"method": "GET",  "path": "/api/traffic",         "description": "Traffic summary per subdomain"},
            {"method": "GET",  "path": "/api/machines",        "description": "Registered compute nodes"},
            {"method": "GET",  "path": "/api/agents",          "description": "All agent environments"},
            {"method": "GET",  "path": "/api/tasks",           "description": "Task queue"},
        ]
    }

@app.get("/api/agent/status")
async def agent_status(user=Depends(get_current_user)):
    """Single-call system health for AI agent consumption."""
    projects   = _load(PROJECTS_FILE)
    health_raw = _load(HEALTH_FILE)
    traffic    = _load(TRAFFIC_FILE)

    unhealthy = []
    for domain, records in health_raw.items():
        latest = records[-1] if records else {}
        if not latest.get("up", True):
            unhealthy.append({"domain": domain, "error": latest.get("error"), "status": latest.get("status")})

    total_req_24h = sum(
        sum(r.get("req", 0) for r in recs)
        for recs in traffic.values()
    )

    return {
        "projects_count":    len(projects),
        "subdomains_count":  sum(len(p.get("subdomains", {})) for p in projects.values()),
        "unhealthy_domains": unhealthy,
        "total_requests_24h": total_req_24h,
    }
