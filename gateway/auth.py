"""
auth.py — API key and JWT authentication for the Gateway.
API keys are stored as environment variables (or a flat file for simple setups).
JWT tokens are issued for dashboard/admin access.
"""
import hashlib
import hmac
import os
import time
from typing import Optional

from fastapi import HTTPException, Security
from fastapi.security import APIKeyHeader
from jose import JWTError, jwt
from passlib.context import CryptContext

SECRET_KEY = os.environ.get("GATEWAY_SECRET", "change-me-in-production-please")
ALGORITHM = "HS256"
TOKEN_EXPIRE_SECONDS = int(os.environ.get("TOKEN_EXPIRE_SECONDS", 86400))  # 24h

# API keys: comma-separated list of "name:key" pairs
# E.g. GATEWAY_API_KEYS=jarvis:abc123,aether:def456
_raw_keys = os.environ.get("GATEWAY_API_KEYS", "default:aether-dev-key")
API_KEYS: dict[str, str] = {}
for entry in _raw_keys.split(","):
    parts = entry.strip().split(":", 1)
    if len(parts) == 2:
        API_KEYS[parts[1]] = parts[0]  # key -> name

api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


def verify_api_key(api_key: str = Security(api_key_header)) -> str:
    """FastAPI dependency: validate X-API-Key header. Returns caller name."""
    if api_key and api_key in API_KEYS:
        return API_KEYS[api_key]
    raise HTTPException(status_code=403, detail="Invalid or missing API key")


def create_jwt(subject: str) -> str:
    payload = {
        "sub": subject,
        "iat": int(time.time()),
        "exp": int(time.time()) + TOKEN_EXPIRE_SECONDS,
    }
    return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)


def verify_jwt(token: str) -> dict:
    try:
        return jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    except JWTError as e:
        raise HTTPException(status_code=401, detail=f"Invalid token: {e}")
