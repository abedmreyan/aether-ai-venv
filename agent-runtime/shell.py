"""
shell.py — Secure shell execution for Agent Runtime.
Runs commands in the agent's workspace, streams output via async generator.
"""
import asyncio
import os
import shlex
from typing import AsyncGenerator

WORKSPACE = os.environ.get("AGENT_WORKSPACE", "/workspace")


async def stream_command(cmd: str) -> AsyncGenerator[str, None]:
    """Execute a shell command and stream stdout+stderr line by line."""
    proc = await asyncio.create_subprocess_shell(
        cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        cwd=WORKSPACE,
        env={**os.environ, "HOME": WORKSPACE},
    )
    async for line in proc.stdout:
        yield line.decode(errors="replace")
    await proc.wait()
    yield f"\n[EXIT {proc.returncode}]\n"


async def run_command(cmd: str, timeout: int = 60) -> dict:
    """Execute a shell command and return combined output + exit code."""
    try:
        proc = await asyncio.create_subprocess_shell(
            cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            cwd=WORKSPACE,
            env={**os.environ, "HOME": WORKSPACE},
        )
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            proc.kill()
            return {"output": "[TIMEOUT]", "exit_code": -1, "success": False}
        return {
            "output": out.decode(errors="replace"),
            "exit_code": proc.returncode,
            "success": proc.returncode == 0,
        }
    except Exception as e:
        return {"output": str(e), "exit_code": -1, "success": False}
