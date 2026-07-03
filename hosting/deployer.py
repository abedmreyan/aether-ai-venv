"""
deployer.py — Docker-based site deployment for Hosting Manager.
Deploys containerized applications from Docker images or Git repos,
and manages Caddy reverse proxy configuration for each site.
"""
import json
import os
import subprocess
from pathlib import Path
from typing import Optional

import docker
from docker.errors import NotFound

CADDY_CONFIG_DIR = Path(os.environ.get("CADDY_CONFIG_DIR", "/data/caddy/sites"))
CADDY_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
CADDY_API = os.environ.get("CADDY_API", "http://caddy:2019")

client = docker.from_env()


def _site_container_name(site_id: str) -> str:
    return f"site-{site_id}"


def deploy_site(
    site_id: str,
    image: str,
    domain: str,
    env_vars: dict | None = None,
    port: int = 80,
    internal_port: int = 8080,
) -> dict:
    """
    Pull image and start a container. Register with Caddy.
    Returns the site record.
    """
    # Remove old container if exists
    try:
        old = client.containers.get(_site_container_name(site_id))
        old.remove(force=True)
    except NotFound:
        pass

    container = client.containers.run(
        image,
        name=_site_container_name(site_id),
        detach=True,
        restart_policy={"Name": "unless-stopped"},
        environment=env_vars or {},
        network="aether-net",
    )

    # Write Caddy site config
    _write_caddy_config(site_id, domain, container.name, internal_port)

    return {
        "site_id": site_id,
        "image": image,
        "domain": domain,
        "container_id": container.id[:12],
        "status": "running",
    }


def _write_caddy_config(site_id: str, domain: str, container_name: str, port: int):
    """Write a Caddy JSON config snippet for this site."""
    config = {
        "match": [{"host": [domain]}],
        "handle": [{
            "handler": "reverse_proxy",
            "upstreams": [{"dial": f"{container_name}:{port}"}],
        }],
        "terminal": True,
    }
    config_path = CADDY_CONFIG_DIR / f"{site_id}.json"
    config_path.write_text(json.dumps(config, indent=2))
    _reload_caddy()


def _reload_caddy():
    """Signal Caddy to reload its configuration."""
    import httpx
    try:
        import requests
        # Build full Caddy config from all site fragments
        base = {
            "apps": {
                "http": {
                    "servers": {
                        "aether_sites": {
                            "listen": [":80", ":443"],
                            "routes": _load_all_routes(),
                        }
                    }
                }
            }
        }
        requests.post(f"{CADDY_API}/load", json=base, timeout=5)
    except Exception:
        pass  # Caddy reload is best-effort; container will still be running


def _load_all_routes() -> list:
    routes = []
    for config_file in CADDY_CONFIG_DIR.glob("*.json"):
        try:
            routes.append(json.loads(config_file.read_text()))
        except Exception:
            pass
    return routes


def remove_site(site_id: str, remove_data: bool = False) -> dict:
    try:
        c = client.containers.get(_site_container_name(site_id))
        c.remove(force=True)
    except NotFound:
        pass
    config_path = CADDY_CONFIG_DIR / f"{site_id}.json"
    if config_path.exists():
        config_path.unlink()
    _reload_caddy()
    return {"site_id": site_id, "removed": True}


def get_site_logs(site_id: str, tail: int = 100) -> str:
    try:
        c = client.containers.get(_site_container_name(site_id))
        return c.logs(tail=tail, timestamps=True).decode(errors="replace")
    except NotFound:
        return ""


def list_sites() -> list[dict]:
    containers = client.containers.list(all=True, filters={"name": "site-"})
    return [
        {
            "site_id": c.name.replace("site-", "", 1),
            "container_id": c.id[:12],
            "status": c.status,
            "image": c.image.tags[0] if c.image.tags else "unknown",
        }
        for c in containers
    ]
