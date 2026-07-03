"""
main.py — Agent Runtime API
FastAPI application that runs inside each agent's Docker container.
Exposes shell, browser, vault, and file management endpoints.
"""
import asyncio
import json
import os

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from pydantic import BaseModel

import browser as _browser
import files as _files
import shell as _shell
import vault as _vault

AGENT_ID = os.environ.get("AGENT_ID", "unknown")

app = FastAPI(
    title="Aether Agent Runtime",
    description="Persistent isolated environment API for an AI agent.",
    version="1.0.0",
)


# ─────────────────────────────────────────────
# Models
# ─────────────────────────────────────────────

class ExecRequest(BaseModel):
    cmd: str
    timeout: int = 60


class NavigateRequest(BaseModel):
    url: str


class BrowserActionRequest(BaseModel):
    action: str          # click | type | evaluate | new_tab
    selector: str | None = None
    text: str | None = None
    script: str | None = None


class VaultStoreRequest(BaseModel):
    key: str
    value: str
    metadata: dict | None = None


class FileWriteRequest(BaseModel):
    path: str
    content: str


# ─────────────────────────────────────────────
# Health
# ─────────────────────────────────────────────

@app.get("/", tags=["health"])
async def root():
    return {"agent_id": AGENT_ID, "status": "ready"}


@app.get("/health", tags=["health"])
async def health():
    import psutil
    return {
        "agent_id": AGENT_ID,
        "cpu_percent": psutil.cpu_percent(interval=0.1),
        "ram_used_mb": psutil.virtual_memory().used // 1024 // 1024,
        "ram_total_mb": psutil.virtual_memory().total // 1024 // 1024,
        "disk_free_gb": psutil.disk_usage("/workspace").free // 1024 ** 3,
    }


# ─────────────────────────────────────────────
# Shell
# ─────────────────────────────────────────────

@app.post("/exec", tags=["shell"])
async def exec_command(req: ExecRequest):
    result = await _shell.run_command(req.cmd, timeout=req.timeout)
    return result


@app.websocket("/stream")
async def stream_exec(ws: WebSocket):
    """WebSocket endpoint: send JSON {"cmd": "..."} to stream output."""
    await ws.accept()
    try:
        data = await ws.receive_text()
        payload = json.loads(data)
        cmd = payload.get("cmd", "")
        async for line in _shell.stream_command(cmd):
            await ws.send_text(line)
    except WebSocketDisconnect:
        pass
    finally:
        await ws.close()


# ─────────────────────────────────────────────
# Browser
# ─────────────────────────────────────────────

@app.post("/browser/navigate", tags=["browser"])
async def browser_navigate(req: NavigateRequest):
    try:
        return await _browser.navigate(req.url)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/browser/screenshot", tags=["browser"])
async def browser_screenshot():
    try:
        data = await _browser.screenshot()
        return {"image_base64": data, "format": "png"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/browser/content", tags=["browser"])
async def browser_content():
    try:
        return {"html": await _browser.get_content()}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/browser/action", tags=["browser"])
async def browser_action(req: BrowserActionRequest):
    try:
        match req.action:
            case "click":
                return await _browser.click(req.selector)
            case "type":
                return await _browser.type_text(req.selector, req.text)
            case "evaluate":
                result = await _browser.evaluate(req.script)
                return {"result": result}
            case "new_tab":
                return await _browser.new_tab()
            case _:
                raise HTTPException(status_code=400, detail=f"Unknown action: {req.action}")
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ─────────────────────────────────────────────
# Credential Vault
# ─────────────────────────────────────────────

@app.post("/vault/store", tags=["vault"])
async def vault_store(req: VaultStoreRequest):
    try:
        _vault.store(req.key, req.value, req.metadata)
        return {"stored": req.key}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/vault/get/{key}", tags=["vault"])
async def vault_get(key: str):
    try:
        return _vault.retrieve(key)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Key '{key}' not found in vault")
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.delete("/vault/delete/{key}", tags=["vault"])
async def vault_delete(key: str):
    _vault.delete(key)
    return {"deleted": key}


@app.get("/vault/keys", tags=["vault"])
async def vault_keys():
    return {"keys": _vault.list_keys()}


# ─────────────────────────────────────────────
# Files
# ─────────────────────────────────────────────

@app.get("/files/list", tags=["files"])
async def files_list(path: str = "."):
    return {"items": _files.list_files(path)}


@app.get("/files/read", tags=["files"])
async def files_read(path: str):
    try:
        content = await _files.read_file(path)
        return {"path": path, "content": content}
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"File not found: {path}")
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))


@app.post("/files/write", tags=["files"])
async def files_write(req: FileWriteRequest):
    try:
        return await _files.write_file(req.path, req.content)
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))


@app.delete("/files/delete", tags=["files"])
async def files_delete(path: str):
    try:
        deleted = _files.delete_file(path)
        return {"deleted": deleted, "path": path}
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))


# ─────────────────────────────────────────────
# Startup / Shutdown
# ─────────────────────────────────────────────

@app.on_event("shutdown")
async def shutdown():
    await _browser.close_browser()
