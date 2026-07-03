"""
main.py — Gateway API
Single public entry point for all Aether V-Env services.
Provides authentication, rate limiting, audit logging, and routing.
Any AI system uses this; internal services are not directly exposed.
"""
import logging
import os
from typing import Optional

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware

from auth import create_jwt, verify_api_key, verify_jwt
from rate_limiter import limiter

# Service URLs (internal Docker network names)
REGISTRY_URL = os.environ.get("REGISTRY_URL", "http://registry:7700")
SCHEDULER_URL = os.environ.get("SCHEDULER_URL", "http://scheduler:7600")
HOSTING_URL = os.environ.get("HOSTING_URL", "http://hosting:7500")

RATE_LIMIT = os.environ.get("RATE_LIMIT", "200/minute")

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("gateway")

app = FastAPI(
    title="Aether Gateway",
    description="Authenticated entry point for Aether AI V-Env infrastructure.",
    version="1.0.0",
)

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, lambda req, exc: JSONResponse(
    status_code=429, content={"detail": "Rate limit exceeded"}
))
app.add_middleware(SlowAPIMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# ─────────────────────────────────────────────
# Auth token issuance
# ─────────────────────────────────────────────

class TokenRequest(BaseModel):
    api_key: str


@app.post("/auth/token", tags=["auth"])
async def issue_token(req: TokenRequest):
    """Exchange an API key for a short-lived JWT."""
    from auth import API_KEYS
    if req.api_key not in API_KEYS:
        raise HTTPException(403, "Invalid API key")
    caller = API_KEYS[req.api_key]
    token = create_jwt(caller)
    return {"access_token": token, "type": "bearer", "caller": caller}


# ─────────────────────────────────────────────
# Health
# ─────────────────────────────────────────────

@app.get("/", tags=["health"])
async def root():
    return {"service": "aether-gateway", "status": "ok"}


@app.get("/health", tags=["health"])
async def health():
    """Check connectivity to all backend services."""
    services = {
        "registry": REGISTRY_URL,
        "scheduler": SCHEDULER_URL,
        "hosting": HOSTING_URL,
    }
    results = {}
    async with httpx.AsyncClient(timeout=3) as client:
        for name, url in services.items():
            try:
                r = await client.get(f"{url}/")
                results[name] = "ok" if r.status_code == 200 else f"error:{r.status_code}"
            except Exception:
                results[name] = "unreachable"
    return {"services": results}


# ─────────────────────────────────────────────
# Generic proxy with auth + logging
# ─────────────────────────────────────────────

SERVICE_MAP = {
    "agents": REGISTRY_URL,
    "machines": REGISTRY_URL,
    "tasks": SCHEDULER_URL,
    "sites": HOSTING_URL,
}


@app.api_route(
    "/{service}/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    tags=["proxy"],
)
@limiter.limit(RATE_LIMIT)
async def proxy(
    service: str,
    path: str,
    request: Request,
    caller: str = Depends(verify_api_key),
):
    """
    Route authenticated requests to the correct internal service.
    All calls pass through here; internal services are not public.
    """
    if service not in SERVICE_MAP:
        raise HTTPException(404, f"Unknown service: '{service}'. Valid: {list(SERVICE_MAP)}")

    target_base = SERVICE_MAP[service]
    target_url = f"{target_base}/{service}/{path}"

    body = await request.body()
    headers = {k: v for k, v in request.headers.items() if k.lower() != "host"}

    logger.info(f"[{caller}] {request.method} /{service}/{path}")

    try:
        async with httpx.AsyncClient(timeout=120) as client:
            resp = await client.request(
                method=request.method,
                url=target_url,
                content=body,
                headers=headers,
                params=dict(request.query_params),
            )
        return Response(
            content=resp.content,
            status_code=resp.status_code,
            media_type=resp.headers.get("content-type", "application/json"),
        )
    except httpx.ConnectError:
        raise HTTPException(503, f"Service '{service}' is unreachable")
    except Exception as e:
        logger.error(f"Proxy error: {e}")
        raise HTTPException(500, str(e))
