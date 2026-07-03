"""
health.py — Machine health reporting for Node Agent.
Reports CPU, RAM, disk, and optional GPU stats.
"""
import platform
import shutil

import psutil


def get_health() -> dict:
    cpu = psutil.cpu_percent(interval=0.5)
    mem = psutil.virtual_memory()
    disk = psutil.disk_usage("/")

    info = {
        "hostname": platform.node(),
        "os": platform.system(),
        "cpu_percent": cpu,
        "cpu_cores": psutil.cpu_count(logical=True),
        "ram_used_gb": round(mem.used / 1024 ** 3, 2),
        "ram_total_gb": round(mem.total / 1024 ** 3, 2),
        "ram_percent": mem.percent,
        "disk_used_gb": round(disk.used / 1024 ** 3, 2),
        "disk_total_gb": round(disk.total / 1024 ** 3, 2),
        "disk_free_gb": round(disk.free / 1024 ** 3, 2),
        "gpu": _gpu_info(),
    }
    return info


def _gpu_info() -> dict | None:
    """Try to get NVIDIA GPU info via nvidia-smi; returns None if unavailable."""
    if shutil.which("nvidia-smi") is None:
        return None
    try:
        import subprocess
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total,memory.used,utilization.gpu",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5
        )
        gpus = []
        for line in result.stdout.strip().splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) == 4:
                gpus.append({
                    "name": parts[0],
                    "memory_total_mb": int(parts[1]),
                    "memory_used_mb": int(parts[2]),
                    "utilization_percent": int(parts[3]),
                })
        return gpus if gpus else None
    except Exception:
        return None


def capacity_score() -> float:
    """
    Returns a 0–100 score of available capacity.
    Higher = more free resources. Used by the Scheduler for allocation decisions.
    """
    mem = psutil.virtual_memory()
    cpu = psutil.cpu_percent(interval=0.1)
    disk = psutil.disk_usage("/")

    ram_free_pct = 100 - mem.percent
    cpu_free_pct = 100 - cpu
    disk_free_pct = (disk.free / disk.total) * 100

    return round((ram_free_pct * 0.5 + cpu_free_pct * 0.4 + disk_free_pct * 0.1), 2)
