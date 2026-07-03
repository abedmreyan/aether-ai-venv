"""
models.py — SQLModel data models for Registry Service.
"""
from datetime import datetime
from typing import Optional

from sqlmodel import Field, SQLModel


class Machine(SQLModel, table=True):
    id: str = Field(primary_key=True)
    address: str                          # e.g. http://192.168.1.10:7800
    registered_at: datetime = Field(default_factory=datetime.utcnow)
    last_seen: Optional[datetime] = None
    capacity_score: float = 100.0         # Updated by health heartbeats
    tags: Optional[str] = None            # Comma-separated, e.g. "gpu,high-ram"


class Agent(SQLModel, table=True):
    id: str = Field(primary_key=True)
    machine_id: str = Field(foreign_key="machine.id")
    status: str = "created"               # created | running | stopped | removed
    vault_key_b64: str                    # AES key for this agent's vault
    created_at: datetime = Field(default_factory=datetime.utcnow)
    last_seen: Optional[datetime] = None
    agent_meta: Optional[str] = None       # JSON string for custom tags/info (renamed from metadata)
