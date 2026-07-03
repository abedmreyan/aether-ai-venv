"""
files.py — Workspace file management for Agent Runtime.
All paths are sandboxed to AGENT_WORKSPACE to prevent directory traversal.
"""
import os
from pathlib import Path

import aiofiles

WORKSPACE = Path(os.environ.get("AGENT_WORKSPACE", "/workspace"))
WORKSPACE.mkdir(parents=True, exist_ok=True)


def _safe_path(relative: str) -> Path:
    """Resolve path safely within workspace, raising on traversal attempts."""
    resolved = (WORKSPACE / relative).resolve()
    if not str(resolved).startswith(str(WORKSPACE.resolve())):
        raise PermissionError(f"Path traversal attempt: {relative}")
    return resolved


def list_files(relative: str = ".") -> list[dict]:
    """List files and directories under a workspace sub-path."""
    root = _safe_path(relative)
    if not root.exists():
        return []
    items = []
    for entry in sorted(root.iterdir()):
        items.append(
            {
                "name": entry.name,
                "type": "dir" if entry.is_dir() else "file",
                "size": entry.stat().st_size if entry.is_file() else None,
                "path": str(entry.relative_to(WORKSPACE)),
            }
        )
    return items


async def read_file(relative: str) -> str:
    """Read a text file from the workspace."""
    path = _safe_path(relative)
    async with aiofiles.open(path, "r", errors="replace") as f:
        return await f.read()


async def write_file(relative: str, content: str) -> dict:
    """Write content to a file, creating parent directories as needed."""
    path = _safe_path(relative)
    path.parent.mkdir(parents=True, exist_ok=True)
    async with aiofiles.open(path, "w") as f:
        await f.write(content)
    return {"path": relative, "bytes": len(content.encode())}


def delete_file(relative: str) -> bool:
    """Delete a file or empty directory."""
    path = _safe_path(relative)
    if path.is_file():
        path.unlink()
        return True
    elif path.is_dir():
        path.rmdir()
        return True
    return False
