"""
docker_manager.py — Docker container lifecycle management for Node Agent.
Uses the docker Python SDK to create, start, stop, and snapshot agent containers.
"""
import os
from pathlib import Path
from typing import Optional

import docker
from docker.errors import NotFound, APIError

RUNTIME_IMAGE = os.environ.get("AGENT_RUNTIME_IMAGE", "aether-agent-runtime:latest")
DATA_ROOT = Path(os.environ.get("AGENT_DATA_ROOT", "/data/agents"))

_client = None

def _get_client():
    """Lazy Docker client init — handles macOS Docker Desktop socket path."""
    global _client
    if _client is not None:
        return _client
    import socket as _sock
    # Try default first
    for base_url in [None, "unix:///var/run/docker.sock", f"unix:///Users/{os.environ.get('HOME','').lstrip('/')}/Library/Group Containers/group.com.docker/var/run/docker.sock"]:
        try:
            if base_url:
                _client = docker.DockerClient(base_url=base_url)
            else:
                _client = docker.from_env()
            _client.ping()
            return _client
        except Exception:
            _client = None
    raise RuntimeError("Could not connect to Docker daemon")

# Module-level alias for backward compat — resolved lazily
class _LazyClient:
    def __getattr__(self, name):
        return getattr(_get_client(), name)

client = _LazyClient()


def _volume_name(agent_id: str, kind: str) -> str:
    return f"agent-{agent_id}-{kind}"


def _container_name(agent_id: str) -> str:
    return f"agent-{agent_id}"


def create_agent(agent_id: str, vault_key: str, port: Optional[int] = None) -> dict:
    """
    Create and start a persistent agent container.
    Creates 4 named volumes: workspace, vault, browser-profile, logs.
    """
    volumes = {
        _volume_name(agent_id, "workspace"): {"bind": "/workspace", "mode": "rw"},
        _volume_name(agent_id, "vault"): {"bind": "/vault", "mode": "rw"},
        _volume_name(agent_id, "browser"): {"bind": "/browser-profile", "mode": "rw"},
        _volume_name(agent_id, "logs"): {"bind": "/logs", "mode": "rw"},
    }

    # Ensure volumes exist
    for v in volumes:
        try:
            client.volumes.get(v)
        except NotFound:
            client.volumes.create(name=v)

    port_bindings = {}
    if port:
        port_bindings["8000/tcp"] = port

    container = client.containers.run(
        RUNTIME_IMAGE,
        name=_container_name(agent_id),
        detach=True,
        restart_policy={"Name": "unless-stopped"},
        volumes=volumes,
        ports=port_bindings if port_bindings else None,
        environment={
            "AGENT_ID": agent_id,
            "VAULT_KEY": vault_key,
            "AGENT_WORKSPACE": "/workspace",
            "AGENT_VAULT": "/vault",
            "AGENT_BROWSER_DIR": "/browser-profile",
        },
        network="aether-net",
    )

    return {
        "agent_id": agent_id,
        "container_id": container.id[:12],
        "status": container.status,
    }


def stop_agent(agent_id: str) -> dict:
    try:
        c = client.containers.get(_container_name(agent_id))
        c.stop(timeout=10)
        return {"agent_id": agent_id, "status": "stopped"}
    except NotFound:
        return {"agent_id": agent_id, "status": "not_found"}


def start_agent(agent_id: str) -> dict:
    try:
        c = client.containers.get(_container_name(agent_id))
        c.start()
        return {"agent_id": agent_id, "status": "running"}
    except NotFound:
        return {"agent_id": agent_id, "status": "not_found"}


def restart_agent(agent_id: str) -> dict:
    try:
        c = client.containers.get(_container_name(agent_id))
        c.restart(timeout=10)
        return {"agent_id": agent_id, "status": "restarted"}
    except NotFound:
        return {"agent_id": agent_id, "status": "not_found"}


def remove_agent(agent_id: str, remove_volumes: bool = False) -> dict:
    """Remove a container and optionally its data volumes."""
    try:
        c = client.containers.get(_container_name(agent_id))
        c.remove(force=True, v=False)
    except NotFound:
        pass

    if remove_volumes:
        for kind in ["workspace", "vault", "browser", "logs"]:
            try:
                v = client.volumes.get(_volume_name(agent_id, kind))
                v.remove()
            except NotFound:
                pass

    return {"agent_id": agent_id, "removed": True, "volumes_removed": remove_volumes}


def snapshot_agent(agent_id: str, tag: str | None = None) -> dict:
    """Commit the container to an image (snapshot of its state)."""
    try:
        c = client.containers.get(_container_name(agent_id))
        image_tag = tag or f"agent-snapshot-{agent_id}:latest"
        image = c.commit(repository=image_tag)
        return {"agent_id": agent_id, "snapshot_image": image_tag, "image_id": image.id[:12]}
    except NotFound:
        return {"agent_id": agent_id, "error": "container not found"}


def list_containers() -> list[dict]:
    """List all agent containers on this machine."""
    containers = client.containers.list(all=True, filters={"name": "agent-"})
    result = []
    for c in containers:
        result.append({
            "container_name": c.name,
            "container_id": c.id[:12],
            "status": c.status,
            "image": c.image.tags[0] if c.image.tags else "unknown",
        })
    return result


def get_container_port(agent_id: str) -> int | None:
    """Return the host-mapped port for an agent container (if any)."""
    try:
        c = client.containers.get(_container_name(agent_id))
        ports = c.ports.get("8000/tcp")
        if ports:
            return int(ports[0]["HostPort"])
    except (NotFound, KeyError, TypeError):
        pass
    return None


def ensure_network():
    """Ensure the shared aether-net Docker network exists. Non-fatal if Docker is unavailable."""
    try:
        client.networks.get("aether-net")
    except Exception:
        try:
            client.networks.create("aether-net", driver="bridge")
        except Exception:
            pass  # Network may already exist or Docker unavailable
